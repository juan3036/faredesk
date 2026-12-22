# H2 retrieval eval

search_rules with k=5.

| Variant | Recall@1 | Recall@5 | MRR | Reachable | Strict recall@1 | Strict recall@5 | Strict MRR |
|---|---:|---:|---:|---:|---:|---:|---:|
| section, no filter | 33% | 59% | 0.422 | 46/46 | 20% | 50% | 0.301 |
| section, family filter **(best)** | 35% | 65% | 0.459 | 46/46 | 22% | 54% | 0.328 |
| fixed, no filter | 17% | 41% | 0.269 | 32/46 | 11% | 24% | 0.168 |
| fixed, family filter | 17% | 46% | 0.284 | 32/46 | 11% | 28% | 0.180 |

Notes:

- A result is relevant when its doc_id and section_number match expected_section or one of the also_relevant sections, at any of the 5 positions. Recall@1 needs a relevant result first; MRR uses the position of the first relevant result.
- Strict columns count only expected_section.
- 46 in-scope questions of 48; out-of-scope ones are not scored.
- The family filter only applies to questions with a fare_family; it keeps that family's chunks plus the special cases.
- Reachable: questions with a relevant section that is the section_number of some stored chunk, the most recall@5 can reach. A fixed chunk takes the section where its window starts, so short sections are often unreachable.
- Best variant: highest MRR, then recall@1, then recall@5 (non-strict).

## Failed questions: section, family filter

No relevant section ranked first; the first 3 results it returned.

### ret-001 (en, easy): found at rank 5

> I'm on the cheapest ticket. Can I move my trip to next Thursday?

Expected `fare_basic §3.1`; also relevant: `fare_basic §8.2`; family: Basic.

1. `fare_basic §6.2` (0.504) In either event the passenger may choose between a refund of the full ticket pri...
2. `special_after_departure §3.1` (0.502) In the event of a no-show on the Basic or the Classic fare, no change and no ref...
3. `special_grace_window §3.2` (0.500) The passenger may change the flight without a change fee, paying only the fare d...

### ret-003 (en, easy): found at rank 2

> Is there a penalty for rebooking a Flex ticket onto a different route?

Expected `fare_flex §3.2`; also relevant: `fare_flex §3.1`; family: Flex.

1. `fare_flex §6.2` (0.641) In either event the passenger may choose between a refund of the full ticket pri...
2. `fare_flex §3.1` **[also relevant]** (0.612) The Flex fare permits voluntary changes of date, time or route, provided that th...
3. `fare_flex §8.1` (0.594) The passenger receives the full ticket price: USD 300.00.

### ret-006 (en, easy): found at rank 2

> On a Basic ticket, what portion of what I paid comes back if I cancel?

Expected `fare_basic §4.1`; also relevant: `fare_basic §4.2`, `fare_basic §8.1`; family: Basic.

1. `special_after_departure §2.2` (0.614) A flight already flown is not refundable, in whole or in part. The amount refund...
2. `fare_basic §8.1` **[also relevant]** (0.608) The passenger receives the taxes and fees only: USD 40.00.
3. `special_airline_changes §3.1` (0.602) A passenger who chooses a refund is entitled to the full ticket price, including...

### ret-008 (es, medium): found at rank 2

> Quiero hacer un change de ruta con mi ticket Flex, ¿hay algún fee?

Expected `fare_flex §3.2`; also relevant: `fare_flex §3.1`; family: Flex.

1. `fare_flex §6.2` (0.641) In either event the passenger may choose between a refund of the full ticket pri...
2. `fare_flex §3.2` **[expected]** (0.637) No change fee applies. The passenger pays only the fare difference, if any.
3. `fare_flex §8.1` (0.614) The passenger receives the full ticket price: USD 300.00.

### ret-010 (en, medium): not in the top 5

> My Flex flight leaves this evening, just a few hours from now. If I cancel now, do I still get everything back?

Expected `fare_flex §4.2`; also relevant: `fare_flex §8.2`; family: Flex.

1. `fare_flex §7.1` (0.654) Once the flight has been flown, no change and no refund is available.
2. `fare_flex §6.1` (0.649) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_flex §7.3` (0.607) A booking already cancelled by the passenger cannot be changed. A refund request...

### ret-011 (en, hard): not in the top 5

> I'm asking for my money back on a Classic booking exactly one week before takeoff. Which bracket am I in?

Expected `fare_classic §4.2`; also relevant: none; family: Classic.

1. `fare_classic §8.1` (0.520) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...
2. `fare_classic §1.1` (0.516) These Conditions govern every ticket issued by Andes Air under the Classic fare....
3. `fare_classic §7.3` (0.515) A booking already cancelled by the passenger cannot be changed. A refund request...

### ret-012 (es, hard): not in the top 5

> Si pido el reembolso de mi tarifa Flex justo un día antes de salir, ¿me devuelven el total?

Expected `fare_flex §4.2`; also relevant: none; family: Flex.

1. `fare_flex §8.1` (0.623) The passenger receives the full ticket price: USD 300.00.
2. `fare_flex §4.3` (0.599) Voluntary refunds are returned to the original payment method.
3. `fare_flex §8.2` (0.596) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...

### ret-013 (en, hard): found at rank 2

> How much more do I get back cancelling three days out on Flex compared with Classic?

Expected `fare_flex §4.2`; also relevant: `fare_classic §4.2`, `fare_flex §8.1`, `fare_classic §8.2`; family: none.

1. `fare_flex §5.3` (0.519) Once 24 hours have passed since the purchase, this Section ceases to apply, no m...
2. `fare_flex §4.2` **[expected]** (0.509) \| Time of the request \| Amount refunded \| \|---\|---\| \| 7 days or more before depa...
3. `fare_flex §8.1` **[also relevant]** (0.500) The passenger receives the full ticket price: USD 300.00.

### ret-015 (es, medium): found at rank 5

> Viajo con la tarifa más económica y necesito despachar una maleta grande, ¿cuánto cuesta?

Expected `fare_basic §2.3`; also relevant: `special_baggage §3.3`, `special_baggage §3.2`, `fare_basic §2.2`; family: Basic.

1. `special_baggage §4.1` (0.645) An overweight bag is accepted for an additional charge of USD 100 per bag. This ...
2. `fare_basic §2.4` (0.623) A bag weighing over 23 kg and up to 32 kg is accepted for an additional charge o...
3. `special_baggage §4.2` (0.583) A bag weighing over 32 kg is not accepted. As the request is denied, no amount i...

### ret-016 (en, hard): found at rank 2

> I already have the suitcase that comes with my Classic ticket. What will one more suitcase in the hold cost me?

Expected `fare_classic §2.3`; also relevant: `fare_classic §8.4`, `special_baggage §3.3`, `special_baggage §3.4`; family: Classic.

1. `fare_classic §2.1` (0.590) The Classic fare includes one (1) carry-on bag and one (1) personal item.
2. `fare_classic §2.3` **[expected]** (0.581) Additional checked bags of up to 23 kg may be added before departure, provided t...
3. `fare_classic §2.2` (0.570) The Classic fare includes one (1) checked bag of up to 23 kg.

### ret-021 (es, medium): not in the top 5

> ¿Cuántas cosas puedo llevar conmigo arriba del avión sin pagar?

Expected `special_baggage §2`; also relevant: `fare_basic §2.1`, `fare_classic §2.1`, `fare_flex §2.1`; family: none.

1. `fare_basic §7.1` (0.522) Once the flight has been flown, no change and no refund is available.
2. `special_baggage §5.1` (0.522) No bag may be added to a flight that has already departed.
3. `fare_flex §8.2` (0.515) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...

### ret-024 (en, medium): not in the top 5

> I bought my ticket this morning for a trip next month and already regret it. Can I get every cent back?

Expected `special_grace_window §3.1`; also relevant: `special_grace_window §2.4`, `fare_basic §5.2`, `fare_classic §5.2`, `fare_flex §5.2`; family: none.

1. `fare_flex §8.1` (0.604) The passenger receives the full ticket price: USD 300.00.
2. `fare_classic §8.1` (0.603) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...
3. `fare_classic §8.2` (0.601) The passenger receives the taxes and fees only: USD 40.00.

### ret-025 (es, hard): not in the top 5

> Compré hace unas horas un vuelo que sale en cuatro días y me arrepentí. ¿Aplica el periodo de arrepentimiento?

Expected `special_grace_window §2.2`; also relevant: `special_grace_window §2.4`, `fare_basic §5.1`, `fare_classic §5.1`, `fare_flex §5.1`; family: none.

1. `special_after_departure §6.1` (0.499) Where Andes Air has cancelled the flight or made a significant schedule change, ...
2. `fare_classic §6.1` (0.480) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_classic §8.2` (0.471) The passenger receives the taxes and fees only: USD 40.00.

### ret-026 (en, medium): found at rank 3

> I purchased two weeks ago, well in advance. Am I still covered by the free cancellation period?

Expected `special_grace_window §2.3`; also relevant: `special_grace_window §2.4`, `fare_basic §5.3`, `fare_classic §5.3`, `fare_flex §5.3`; family: none.

1. `fare_basic §7.3` (0.486) A booking already cancelled by the passenger cannot be changed. A refund request...
2. `fare_classic §7.3` (0.481) A booking already cancelled by the passenger cannot be changed. A refund request...
3. `fare_basic §5.3` **[also relevant]** (0.465) Once 24 hours have passed since the purchase, this Section ceases to apply, no m...

### ret-027 (es, hard): not in the top 5

> Con tarifa Basic, ¿puedo cambiar la fecha si lo pido pocas horas después de comprar con un mes de anticipación?

Expected `fare_basic §5.2`; also relevant: `special_grace_window §3.2`, `fare_basic §3.2`; family: Basic.

1. `special_grace_window §2.2` (0.521) At the time of purchase, the flight must have been 7 days (168 hours) or more aw...
2. `special_grace_window §2.1` (0.504) The request must be received no more than 24 hours after the purchase. The perio...
3. `fare_basic §5.1` (0.435) The grace window applies only if both of the following conditions are met: 1. Th...

### ret-028 (en, hard): not in the top 5

> Within the first day after buying a Classic ticket, will they still charge me the $75 to rebook?

Expected `fare_classic §5.2`; also relevant: `special_grace_window §3.2`; family: Classic.

1. `fare_classic §8.1` (0.566) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...
2. `fare_classic §8.2` (0.554) The passenger receives the taxes and fees only: USD 40.00.
3. `fare_classic §6.2` (0.538) In either event the passenger may choose between a refund of the full ticket pri...

### ret-031 (en, easy): not in the top 5

> Andes Air scrapped my flight. What are my options?

Expected `special_airline_changes §3`; also relevant: `special_airline_changes §3.3`, `special_airline_changes §2.1`, `fare_basic §6.2`, `fare_classic §6.2`, `fare_flex §6.2`; family: none.

1. `fare_basic §6.1` (0.702) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
2. `fare_classic §6.1` (0.696) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_flex §6.1` (0.678) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...

### ret-032 (es, medium): found at rank 3

> La aerolínea atrasó mi vuelo nacional cuatro horas. ¿Tengo derecho a algo?

Expected `special_airline_changes §2.2`; also relevant: `fare_basic §6.1`, `fare_classic §6.1`, `fare_flex §6.1`; family: none.

1. `special_after_departure §6.1` (0.590) Where Andes Air has cancelled the flight or made a significant schedule change, ...
2. `special_airline_changes §4.1` (0.587) If the schedule change is of less than 3 hours on a domestic flight, or of less ...
3. `fare_classic §6.1` **[also relevant]** (0.580) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...

### ret-033 (en, hard): not in the top 5

> The carrier pushed my overseas flight back by five hours. Can I get a full refund free of charge?

Expected `special_airline_changes §4.1`; also relevant: `special_airline_changes §4.2`, `special_airline_changes §2.2`, `fare_basic §6.3`, `fare_classic §6.3`, `fare_flex §6.3`; family: none.

1. `special_after_departure §2.2` (0.655) A flight already flown is not refundable, in whole or in part. The amount refund...
2. `special_airline_changes §3.1` (0.647) A passenger who chooses a refund is entitled to the full ticket price, including...
3. `fare_basic §4.2` (0.622) The amount refunded does not vary with the time remaining to departure: \| Time o...

### ret-034 (es, hard): found at rank 3

> Me corrieron la hora de salida exactamente 3 horas en un vuelo dentro del país, ¿eso cuenta como cambio importante?

Expected `special_airline_changes §2.3`; also relevant: `special_airline_changes §2.2`; family: none.

1. `special_airline_changes §4.1` (0.601) If the schedule change is of less than 3 hours on a domestic flight, or of less ...
2. `special_after_departure §6.1` (0.575) Where Andes Air has cancelled the flight or made a significant schedule change, ...
3. `special_airline_changes §2.2` **[also relevant]** (0.572) A schedule change is significant where Andes Air has moved the departure by the ...

### ret-035 (en, hard): not in the top 5

> My Basic ticket normally can't be rebooked, but the airline called off the flight. Can I move to another day without paying?

Expected `special_airline_changes §3.2`; also relevant: `fare_basic §6.2`; family: Basic.

1. `fare_basic §7.1` (0.678) Once the flight has been flown, no change and no refund is available.
2. `special_after_departure §2.2` (0.661) A flight already flown is not refundable, in whole or in part. The amount refund...
3. `special_after_departure §2.1` (0.655) A flight already flown cannot be changed. The request will be denied.

### ret-037 (es, medium): found at rank 4

> No me presenté al vuelo y tengo tarifa Basic, ¿al menos me devuelven los impuestos?

Expected `special_after_departure §3.1`; also relevant: `fare_basic §7.2`; family: Basic.

1. `fare_basic §8.1` (0.603) The passenger receives the taxes and fees only: USD 40.00.
2. `fare_basic §7.1` (0.546) Once the flight has been flown, no change and no refund is available.
3. `special_after_departure §2.2` (0.543) A flight already flown is not refundable, in whole or in part. The amount refund...

### ret-038 (en, hard): found at rank 4

> I missed my Flex flight and never cancelled it. Is any of it refundable?

Expected `special_after_departure §3.2`; also relevant: `fare_flex §7.2`, `special_after_departure §5`; family: Flex.

1. `fare_flex §7.1` (0.694) Once the flight has been flown, no change and no refund is available.
2. `fare_flex §7.3` (0.646) A booking already cancelled by the passenger cannot be changed. A refund request...
3. `special_after_departure §2.2` (0.619) A flight already flown is not refundable, in whole or in part. The amount refund...

### ret-039 (es, hard): not in the top 5

> Perdí el avión con tarifa Flex, ¿me lo pueden pasar para mañana?

Expected `special_after_departure §3.3`; also relevant: `fare_flex §7.2`; family: Flex.

1. `fare_flex §7.1` (0.627) Once the flight has been flown, no change and no refund is available.
2. `fare_flex §6.1` (0.570) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_flex §3.4` (0.552) If the price of the new flight is not known when the change is approved, the app...

### ret-040 (en, medium): not in the top 5

> I already took the trip. Can I get part of the fare back afterwards?

Expected `special_after_departure §2.2`; also relevant: `fare_basic §7.1`, `fare_classic §7.1`, `fare_flex §7.1`; family: none.

1. `fare_classic §8.1` (0.690) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...
2. `fare_classic §8.2` (0.672) The passenger receives the taxes and fees only: USD 40.00.
3. `fare_basic §8.1` (0.666) The passenger receives the taxes and fees only: USD 40.00.

### ret-041 (es, medium): not in the top 5

> Anulé mi reserva la semana pasada y todavía no veo el dinero, ¿cuánto me van a devolver?

Expected `special_after_departure §4.2`; also relevant: `fare_basic §7.3`, `fare_classic §7.3`, `fare_flex §7.3`; family: none.

1. `fare_classic §8.1` (0.526) The passenger receives the taxes and fees (USD 40.00) plus 50% of the base fare ...
2. `fare_classic §4.3` (0.523) Voluntary refunds are returned to the original payment method.
3. `fare_basic §4.3` (0.520) Voluntary refunds are returned to the original payment method.

### ret-042 (en, hard): found at rank 5

> If I call off my booking an hour before departure, does that count as not showing up?

Expected `special_after_departure §3.4`; also relevant: `special_after_departure §1.2`; family: none.

1. `fare_classic §6.1` (0.586) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
2. `fare_basic §6.1` (0.572) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_flex §6.1` (0.569) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...

### ret-043 (es, hard): not in the top 5

> Compré hace 3 horas y la aerolínea canceló el vuelo, ¿qué regla manda: el periodo de gracia o la cancelación de la aerolínea?

Expected `special_airline_changes §5`; also relevant: `special_grace_window §4.1`, `fare_basic §1.4`, `fare_classic §1.4`, `fare_flex §1.4`; family: none.

1. `special_airline_changes §2.1` (0.731) An airline cancellation gives rise to the rights established in Section 3 in all...
2. `special_airline_changes §1.2` (0.685) For the purposes of these Conditions: - **"Airline cancellation"** means the can...
3. `special_after_departure §6.1` (0.671) Where Andes Air has cancelled the flight or made a significant schedule change, ...

### ret-044 (en, hard): found at rank 2

> Which rule wins if I was a no-show but the airline had also moved my departure by seven hours on an international route?

Expected `special_after_departure §6.1`; also relevant: `special_airline_changes §5`, `fare_basic §1.4`, `fare_classic §1.4`, `fare_flex §1.4`; family: none.

1. `special_airline_changes §2.1` (0.666) An airline cancellation gives rise to the rights established in Section 3 in all...
2. `special_after_departure §6.1` **[expected]** (0.656) Where Andes Air has cancelled the flight or made a significant schedule change, ...
3. `special_after_departure §3.4` (0.653) A passenger who cancels before departure is not a no-show. The booking is then g...

### ret-045 (en, medium): not in the top 5

> How do you decide whether my trip counts as international?

Expected `special_airline_changes §1.2`; also relevant: `fare_basic §1.2`, `fare_classic §1.2`, `fare_flex §1.2`; family: none.

1. `special_airline_changes §4.1` (0.379) If the schedule change is of less than 3 hours on a domestic flight, or of less ...
2. `fare_basic §6.1` (0.376) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...
3. `fare_classic §6.1` (0.369) This Section applies where: - Andes Air cancels the flight; or - Andes Air makes...

## Out-of-scope questions

Top-1 score returned for questions no document answers; a score threshold should fall below in-scope answers and above these.

| Question | section, no filter | section, family filter | fixed, no filter | fixed, family filter |
|---|---:|---:|---:|---:|
| ret-047: Can I bring my dog in the cabin with me? | 0.322 | 0.322 | 0.235 | 0.235 |
| ret-048: ¿El pasaje incluye comida a bordo? | 0.504 | 0.504 | 0.499 | 0.499 |
