# Test cases: change and refund requests

Reference table for the future tests of the decision and amount calculation function. Based on [domain.md](domain.md), which remains the source of truth.

## Shared assumptions

- `now` = **2026-12-15 12:00** for every case. All times are in the same time zone.
- Unless the row says otherwise, `booked_at` = **2026-11-01 10:00** (outside the 24-hour grace window).
- Unless the row says otherwise: `status = confirmed`, no airline schedule change, the flight has not departed yet, and the message has no special reasons.
- Bookings use these amounts (`ticket_price` / `taxes_amount` → `base_fare`):
  - Basic: 120.00 / 30.00 → 90.00
  - Classic: 200.00 / 40.00 → 160.00
  - Flex: 300.00 / 50.00 → 250.00
- "Escalate" means no amount is calculated or promised.

## Cases

| # | Booking (fare, price / taxes, purchase) | Departure | Request | Other data | Decision | Rule | Refund | Charge | What it tests |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Classic, 200 / 40 | 2027-01-10 12:00 | Refund | — | approve | R07 | 120.00 | 0.00 | Normal case: taxes + 50% of `base_fare` |
| 2 | Classic, 200 / 40 | 2026-12-22 12:00 | Refund | Exactly 168 h to departure | approve | R07 | 120.00 | 0.00 | Edge: 168 h exactly still counts as "7 days or more" |
| 3 | Classic, 200 / 40 | 2026-12-22 11:59 | Refund | 167 h 59 min to departure | approve | R08 | 40.00 | 0.00 | One minute under 168 h: taxes only (approve, not deny) |
| 4 | Flex, 300 / 50 | 2026-12-16 12:00 | Refund | Exactly 24 h to departure | approve | R09 | 300.00 | 0.00 | Edge: 24 h exactly still gets 100% |
| 5 | Flex, 300 / 50 | 2026-12-16 11:59 | Refund | 23 h 59 min to departure | approve | R10 | 175.00 | 0.00 | One minute under 24 h: taxes + 50% of `base_fare` |
| 6 | Flex, 300 / 50 | 2026-12-14 12:00 | Refund | `travel_outcome = no_show` | approve | R23 | 50.00 | 0.00 | Special: no-show on Flex refunds taxes only |
| 7 | Basic, 120 / 30, bought 2026-12-14 13:00 | 2027-01-10 12:00 | Refund | 23 h since purchase | approve | R01 | 120.00 | 0.00 | Grace window: full refund even on Basic |
| 8 | Basic, 120 / 30, bought 2026-12-14 12:00 | 2027-01-10 12:00 | Refund | Exactly 24 h since purchase | approve | R01 | 120.00 | 0.00 | Edge: 24 h exactly after purchase is still inside the window (`<=`) |
| 9 | Basic, 120 / 30, bought 2026-12-14 11:59 | 2027-01-10 12:00 | Refund | 24 h 1 min since purchase | approve | R06 | 30.00 | 0.00 | One minute past the window: fare rules, taxes only |
| 10 | Basic, 120 / 30, bought 2026-12-15 07:00 | 2026-12-18 07:00 | Change | 5 h since purchase; 72 h between purchase and departure; `new_price` = 120.00 | deny | R03 | 0.00 | 0.00 | Window does not apply (bought less than 7 days before), Basic change not allowed |
| 11 | Basic, 120 / 30, bought 2026-12-15 08:00 | 2026-12-22 08:00 | Change | 4 h since purchase; exactly 168 h between purchase and departure; `new_price` = 150.00 | approve | R02 | 0.00 | 30.00 | Edge: 168 h exactly at purchase enables the window; fare difference only, no fee |
| 12 | Classic, 200 / 40 | 2027-01-10 12:00 | Change | `new_price` = 250.00 | approve | R04 | 0.00 | 125.00 | USD 75 fee + fare difference (50.00) |
| 13 | Flex, 300 / 50 | 2027-01-10 12:00 | Change | `new_price` = 280.00 (cheaper) | approve | R05 | 0.00 | 0.00 | `max(0, new_price - ticket_price)`: cheaper flight, difference not refunded |
| 14 | Basic, 120 / 30 | 2026-12-16 06:00 | Refund | `status = cancelled`, `cancelled_by = airline`; 18 h to departure | approve | R11 | 120.00 | 0.00 | Special: airline cancellation overrides fare rules (full refund on Basic) |
| 15 | Flex, 300 / 50 | 2027-01-10 12:00 | Refund | Customer mentions a medical reason | escalate | E03 | — | — | Special: medical reason escalates even though the fare allows a full refund |

## Rules not covered by these 15 cases

Candidates for later cases: R12 to R14 (airline change and significant schedule change, including the 3 h / 6 h thresholds), R19 to R22 and R24 (flown, cancelled by the passenger, no-show on Basic/Classic, change on a Flex no-show), change with unknown `new_price`, E01, E02, E04, E06, instructions inside the message (9.2) and messages with several requests (9.3).
