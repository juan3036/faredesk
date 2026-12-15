CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS bookings (
    pnr            text          PRIMARY KEY CHECK (char_length(pnr) = 6),
    passenger_name text          NOT NULL,
    email          text          NOT NULL,
    fare_family    text          NOT NULL CHECK (fare_family IN ('Basic', 'Classic', 'Flex')),
    origin         text          NOT NULL CHECK (origin ~ '^[A-Z]{3}$'),       -- IATA code
    destination    text          NOT NULL CHECK (destination ~ '^[A-Z]{3}$'),  -- IATA code
    departure_at   timestamptz   NOT NULL,
    ticket_price   numeric(10,2) NOT NULL,
    currency       text          NOT NULL,
    status         text          NOT NULL CHECK (status IN ('confirmed', 'cancelled', 'changed')),
    booked_at      timestamptz   NOT NULL,
    taxes_amount   numeric(10,2) NOT NULL,
    cancelled_by   text          NULL CHECK (cancelled_by IN ('passenger', 'airline')),
    -- Set only when the airline moved the flight.
    airline_original_departure_at timestamptz NULL,
    travel_outcome text          NULL CHECK (travel_outcome IN ('flown', 'no_show')),

    CONSTRAINT bookings_taxes_amount_range_check
        CHECK (taxes_amount BETWEEN 0 AND ticket_price),
    CONSTRAINT bookings_cancelled_by_status_check
        CHECK ((cancelled_by IS NOT NULL) = (status = 'cancelled')),
    CONSTRAINT bookings_airline_change_status_check
        CHECK (airline_original_departure_at IS NULL OR status = 'changed'),
    CONSTRAINT bookings_travel_outcome_status_check
        CHECK (travel_outcome IS NULL OR status <> 'cancelled')
);
