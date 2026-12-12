from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from .models import Booking, Bus, Seat


class UserRegisterSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=True)
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ['username', 'email', 'password']

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate(self, attrs):
        # Run the AUTH_PASSWORD_VALIDATORS from settings; report errors under "password".
        candidate = User(username=attrs.get('username'), email=attrs.get('email'))
        try:
            validate_password(attrs['password'], user=candidate)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'password': list(error.messages)})
        return attrs

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data['username'],
            email=validated_data['email'],
            password=validated_data['password']
        )
        return user


# ---------------------------------------------------------------------------
# Request bodies for booking and cancellation
# ---------------------------------------------------------------------------

SEATS_REQUIRED_MESSAGE = "Provide at least one seat in 'seats'."
BOOKINGS_REQUIRED_MESSAGE = "Provide at least one booking in 'bookings'."
TRAVEL_DATE_REQUIRED_MESSAGE = "Provide a 'travel_date' in YYYY-MM-DD format."


def id_list_field(required_message):
    """A non-empty list of positive integer IDs, with one friendly message for
    every way the list itself can be missing or malformed."""
    return serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        error_messages={
            'required': required_message,
            'null': required_message,
            'not_a_list': required_message,
            'empty': required_message,
        },
    )


def reject_duplicates(value, label):
    if len(value) != len(set(value)):
        raise serializers.ValidationError(f"Duplicate {label} IDs are not allowed.")
    return value


def booking_window_end():
    return timezone.localdate() + timedelta(days=settings.BOOKING_WINDOW_DAYS)


class RequestSerializer(serializers.Serializer):
    """Base for request bodies whose errors are reported as one {"error": "..."} string.

    item_error_messages: per list field, the message used when an item in the
    list is invalid (DRF reports those as a dict of index -> errors).
    """

    item_error_messages = {}
    invalid_body_message = "Request body must be a JSON object."

    def first_error_message(self):
        errors = self.errors
        for name in self.fields:
            if name not in errors:
                continue
            error = errors[name]
            if isinstance(error, dict):
                return self.item_error_messages.get(name, "Invalid value.")
            return str(error[0])
        # Only non_field_errors left: the body itself was not an object.
        return self.invalid_body_message


class BookingRequestSerializer(RequestSerializer):
    """Validates {"seats": [<seat id>, ...], "travel_date": "YYYY-MM-DD"}."""

    seats = id_list_field(SEATS_REQUIRED_MESSAGE)
    travel_date = serializers.DateField(
        error_messages={
            'required': TRAVEL_DATE_REQUIRED_MESSAGE,
            'null': TRAVEL_DATE_REQUIRED_MESSAGE,
            'invalid': TRAVEL_DATE_REQUIRED_MESSAGE,
        },
    )

    item_error_messages = {'seats': "Seat IDs must be positive whole numbers."}
    invalid_body_message = SEATS_REQUIRED_MESSAGE

    def validate_seats(self, value):
        return reject_duplicates(value, "seat")

    def validate_travel_date(self, value):
        if value < timezone.localdate():
            raise serializers.ValidationError("You can't book a journey in the past.")
        if value > booking_window_end():
            raise serializers.ValidationError(
                f"Bookings open {settings.BOOKING_WINDOW_DAYS} days before travel. "
                "Please choose an earlier date."
            )
        return value


class CancellationRequestSerializer(RequestSerializer):
    """Validates {"bookings": [<booking id>, ...]}.

    Cancellation is by booking ID: a seat ID alone no longer identifies a
    booking, because the same seat can be booked on many dates.
    """

    bookings = id_list_field(BOOKINGS_REQUIRED_MESSAGE)

    item_error_messages = {'bookings': "Booking IDs must be positive whole numbers."}
    invalid_body_message = BOOKINGS_REQUIRED_MESSAGE

    def validate_bookings(self, value):
        return reject_duplicates(value, "booking")


# ---------------------------------------------------------------------------
# Buses and seats
# ---------------------------------------------------------------------------

def context_travel_date(context):
    """The date the view looked up availability for, as YYYY-MM-DD (None when not a read)."""
    travel_date = context.get('travel_date')
    return travel_date.isoformat() if travel_date else None


class SeatSerializer(serializers.ModelSerializer):
    # Availability depends on the date, so the view works out which seats are
    # taken on the requested trip and passes them in as context.
    is_booked = serializers.SerializerMethodField()

    class Meta:
        model = Seat
        fields = ['id', 'seat_number', 'is_booked', 'row', 'column', 'seat_type']

    def get_is_booked(self, seat):
        return seat.id in self.context.get('booked_seat_ids', ())


class BusSerializer(serializers.ModelSerializer):
    """Bus detail (with its seat map for one date) and bus create/update."""

    seats = SeatSerializer(many=True, read_only=True)
    travel_date = serializers.SerializerMethodField()

    class Meta:
        model = Bus
        fields = '__all__'

    def get_travel_date(self, bus):
        return context_travel_date(self.context)

    def validate_no_of_seats(self, value):
        # Seats are generated once when the bus is created; changing the number
        # later would not add or remove any seats.
        if self.instance is not None and value != self.instance.no_of_seats:
            raise serializers.ValidationError("Seat count can't be changed after the bus is created.")
        return value


class BusListSerializer(serializers.ModelSerializer):
    """Bus search results: a free-seat count for one date instead of every seat."""

    available_seats = serializers.IntegerField(read_only=True)
    travel_date = serializers.SerializerMethodField()

    class Meta:
        model = Bus
        fields = [
            'id', 'bus_name', 'bus_number', 'origin', 'destination', 'features',
            'start_time', 'reach_time', 'no_of_seats', 'price',
            'available_seats', 'travel_date',
        ]

    def get_travel_date(self, bus):
        return context_travel_date(self.context)


class BusSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Bus
        fields = ['id', 'bus_name', 'bus_number', 'origin', 'destination', 'start_time', 'reach_time']


# ---------------------------------------------------------------------------
# Bookings
# ---------------------------------------------------------------------------

class BookedSeatSerializer(serializers.ModelSerializer):
    """A seat inside a booking: no availability flag, it is booked by definition."""

    class Meta:
        model = Seat
        fields = ['id', 'seat_number', 'row', 'column', 'seat_type']


class BookingSerializer(serializers.ModelSerializer):
    bus = BusSummarySerializer(source="trip.bus", read_only=True)
    seat = BookedSeatSerializer(read_only=True)
    user = serializers.StringRelatedField(read_only=True)
    travel_date = serializers.DateField(source="trip.travel_date", read_only=True)
    price = serializers.DecimalField(
        source="price_paid",
        max_digits=10,
        decimal_places=2,
        read_only=True,
    )
    origin = serializers.CharField(source="trip.bus.origin", read_only=True)
    destination = serializers.CharField(source="trip.bus.destination", read_only=True)

    class Meta:
        model = Booking
        fields = [
            'id', 'user', 'trip', 'travel_date', 'bus', 'seat',
            'price', 'price_paid', 'origin', 'destination', 'booking_time',
        ]
        read_only_fields = fields
