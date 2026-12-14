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
    booked_at      timestamptz   NOT NULL
);
