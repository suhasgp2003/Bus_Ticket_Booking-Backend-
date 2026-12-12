from datetime import date

from django.contrib.auth import authenticate
from django.db import transaction
from django.db.models import Count, OuterRef, ProtectedError, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .emails import (
    send_account_created_email,
    send_booking_cancellation_email,
    send_booking_confirmation_email,
)
from .models import Booking, Bus, Seat, Trip
from .permissions import IsAdminOrReadOnly
from .serializers import (
    BookingRequestSerializer,
    BookingSerializer,
    BusListSerializer,
    BusSerializer,
    CancellationRequestSerializer,
    UserRegisterSerializer,
)


def parse_request(serializer_class, data):
    """Return (validated_data, None) or (None, 400 Response) in the {"error": ...} format."""
    serializer = serializer_class(data=data)
    if serializer.is_valid():
        return serializer.validated_data, None
    return None, Response(
        {"error": serializer.first_error_message()},
        status=status.HTTP_400_BAD_REQUEST,
    )


def parse_date_param(request):
    """Read ?date=YYYY-MM-DD (default: today). Return (date, None) or (None, 400 Response)."""
    raw = request.query_params.get("date")
    if not raw:
        return timezone.localdate(), None
    try:
        return date.fromisoformat(raw), None
    except ValueError:
        return None, Response(
            {"error": "Date must be in YYYY-MM-DD format."},
            status=status.HTTP_400_BAD_REQUEST,
        )


def has_departed(bus, travel_date):
    """True once the bus has left on that date (local time)."""
    today = timezone.localdate()
    if travel_date != today:
        return travel_date < today
    return bus.start_time <= timezone.localtime().time()


def with_available_seats(buses, travel_date):
    """Annotate each bus with its free-seat count on travel_date, in the same query.

    Both counts are correlated subqueries, so the list costs one query however
    many buses there are.
    """
    seat_count = (
        Seat.objects.filter(bus=OuterRef("pk"))
        .order_by().values("bus").annotate(n=Count("id")).values("n")
    )
    booked_count = (
        Booking.objects.filter(trip__bus=OuterRef("pk"), trip__travel_date=travel_date)
        .order_by().values("trip__bus").annotate(n=Count("id")).values("n")
    )
    return buses.annotate(
        available_seats=Coalesce(Subquery(seat_count), Value(0))
        - Coalesce(Subquery(booked_count), Value(0))
    )


# Create your views here.
class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        serializer = UserRegisterSerializer(data=request.data)
        if serializer.is_valid():
            with transaction.atomic():
                user = serializer.save()
                token, created = Token.objects.get_or_create(user=user)
                transaction.on_commit(lambda: send_account_created_email(user))
            # user_id lets the frontend sign the new user in straight away (same shape as login).
            return Response({'token': token.key, 'user_id': user.id}, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class LoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        username=request.data.get('username')
        password=request.data.get('password')
        user=authenticate(username=username,password=password)
        if user:
            token, created = Token.objects.get_or_create(user=user)
            return Response({'token': token.key, 'user_id': user.id}, status=status.HTTP_200_OK)
        return Response({'error': 'Invalid credentials'}, status=status.HTTP_401_UNAUTHORIZED)


class BusListCreateView(generics.ListCreateAPIView):
    """GET /buses/?date=YYYY-MM-DD lists buses with free seats on that date (default today)."""

    queryset = Bus.objects.all()
    serializer_class = BusSerializer
    permission_classes = [IsAdminOrReadOnly]

    def list(self, request, *args, **kwargs):
        travel_date, error_response = parse_date_param(request)
        if error_response:
            return error_response

        buses = with_available_seats(Bus.objects.all(), travel_date).order_by("start_time", "id")
        serializer = BusListSerializer(
            buses,
            many=True,
            context={**self.get_serializer_context(), "travel_date": travel_date},
        )
        return Response(serializer.data)


class BusDetailView(generics.RetrieveUpdateDestroyAPIView):
    """GET /buses/<id>/?date=YYYY-MM-DD returns the seat map for that date (default today)."""

    # prefetch_related loads the seats in one extra query.
    queryset = Bus.objects.prefetch_related('seats')
    serializer_class = BusSerializer
    permission_classes = [IsAdminOrReadOnly]

    def retrieve(self, request, *args, **kwargs):
        travel_date, error_response = parse_date_param(request)
        if error_response:
            return error_response

        bus = self.get_object()
        booked_seat_ids = set(
            Booking.objects.filter(trip__bus=bus, trip__travel_date=travel_date)
            .values_list("seat_id", flat=True)
        )
        serializer = self.get_serializer(
            bus,
            context={
                **self.get_serializer_context(),
                "travel_date": travel_date,
                "booked_seat_ids": booked_seat_ids,
            },
        )
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"error": "This bus has active bookings and can't be deleted. Cancel them first."},
                status=status.HTTP_409_CONFLICT,
            )


class BookingView(APIView):
    """POST {"seats": [<seat id>, ...], "travel_date": "YYYY-MM-DD"}"""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        data, error_response = parse_request(BookingRequestSerializer, request.data)
        if error_response:
            return error_response
        seat_ids, travel_date = data["seats"], data["travel_date"]

        with transaction.atomic():
            seats = list(Seat.objects.select_related("bus").filter(id__in=seat_ids))

            if len(seats) != len(seat_ids):
                return Response(
                    {"error": "One or more seats do not exist."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if len({seat.bus_id for seat in seats}) > 1:
                return Response(
                    {"error": "All seats in one booking must be on the same bus."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            bus = seats[0].bus
            if has_departed(bus, travel_date):
                return Response(
                    {"error": "This bus has already departed. Please choose another date."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Lock this bus's trip on this date. Concurrent bookings for the same
            # trip queue here one at a time, so the availability check below
            # cannot race. If two requests create the trip at once, the unique
            # (bus, travel_date) constraint makes one of them fetch and lock the
            # other's row instead.
            trip, _ = Trip.objects.select_for_update().get_or_create(
                bus=bus, travel_date=travel_date
            )

            taken = list(
                Booking.objects.filter(trip=trip, seat_id__in=seat_ids)
                .order_by("seat_id")
                .values_list("seat__seat_number", flat=True)
            )
            if taken:
                return Response(
                    {"error": "Some seats are already booked.", "seats": taken},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            trip.bus = bus  # already loaded; saves a query when serialising
            bookings = Booking.objects.bulk_create([
                Booking(user=request.user, trip=trip, seat=seat, price_paid=bus.price)
                for seat in seats
            ])
            transaction.on_commit(
                lambda: send_booking_confirmation_email(request.user, bookings)
            )

        return Response(
            BookingSerializer(bookings, many=True).data,
            status=status.HTTP_201_CREATED,
        )


class BookingCancellationView(APIView):
    """DELETE {"bookings": [<booking id>, ...]}"""

    permission_classes = [IsAuthenticated]

    def delete(self, request):
        data, error_response = parse_request(CancellationRequestSerializer, request.data)
        if error_response:
            return error_response
        booking_ids = data["bookings"]

        with transaction.atomic():
            # Only the user's own bookings are visible here, so another user's
            # booking looks exactly like one that doesn't exist.
            bookings = list(
                Booking.objects.select_for_update(of=("self",))
                .select_related("trip__bus", "seat")
                .filter(id__in=booking_ids, user=request.user)
            )

            found_ids = {booking.id for booking in bookings}
            missing_ids = [booking_id for booking_id in booking_ids if booking_id not in found_ids]
            if missing_ids:
                return Response(
                    {"error": "One or more bookings were not found.", "bookings": missing_ids},
                    status=status.HTTP_404_NOT_FOUND,
                )

            departed_ids = [
                booking.id for booking in bookings
                if has_departed(booking.trip.bus, booking.trip.travel_date)
            ]
            if departed_ids:
                return Response(
                    {"error": "Journeys that have already departed can't be cancelled.", "bookings": departed_ids},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            Booking.objects.filter(id__in=found_ids).delete()
            transaction.on_commit(
                lambda: send_booking_cancellation_email(request.user, bookings)
            )

        return Response(
            {
                "message": "Booking cancelled successfully.",
                "cancelled_bookings": [booking.id for booking in bookings],
                "cancelled_seats": [booking.seat.seat_number for booking in bookings],
            },
            status=status.HTTP_200_OK,
        )


class UserBookingsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request,user_id):
        if request.user.id != user_id:
            return Response({'error': 'You can only view your own bookings'}, status=status.HTTP_403_FORBIDDEN)

        booking=(
            Booking.objects.filter(user_id=user_id)
            .select_related("trip__bus", "seat", "user")
            .order_by("-trip__travel_date", "-booking_time")
        )
        serializer=BookingSerializer(booking,many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
