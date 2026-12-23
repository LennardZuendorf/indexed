=== PAY-204 | Customers charged twice when the card processor times out
@updated 2026-02-05T09:14:00.000+0000
When the processor does not answer within 10 seconds, checkout sends the capture again. If the first capture went through, the customer ends up with two charges for one shipment.

## Impact

31 customers last week, all refunded by hand.
--- comment priya
Fixed by sending the same `Idempotency-Key` header on every attempt for one order. The processor now returns the original capture instead of creating a second one.
=== PAY-211 | Refund stays pending after the original card has expired
@updated 2026-02-12T10:00:00.000+0000
Refunds to a card that expired after the purchase stay in state `pending_network` forever. Support has to pay these customers back through a bank transfer.

- Ask the processor for the replacement card token
- Fall back to a payout after five days
=== PAY-219 | Webhook signature check rejects valid events after secret rotation
@updated 2026-02-20T16:25:00.000+0000
After the signing secret was rotated, every event from the processor failed with `ERR_SIG_MISMATCH` until the deploy finished. The verifier only knows one secret at a time.
--- comment lars
The verifier accepts the current and the previous secret for 24 hours. Rotation no longer drops events.
=== PAY-226 | Rounding difference of one cent on multi-currency invoices
@updated 2026-03-02T08:45:00.000+0000
Invoices in SEK with line items priced in EUR differ from the ledger by 0.01. Each line is converted and rounded on its own, while the ledger converts the total.

Decision: convert the total and put the remainder on the largest line.
=== PAY-233 | Payout file rejected by the bank because of umlauts in names
@updated 2026-03-11T12:12:00.000+0000
The bank rejected the SEPA payout file for couriers. Names such as Jürgen and Åsa contain characters outside the allowed set for `pain.001`.
--- comment priya
Names are transliterated before the file is written: ü becomes ue and å becomes aa.
=== PAY-240 | Dunning emails go out to customers who already paid
@updated 2026-03-19T07:30:00.000+0000
Reminder emails are generated at midnight from a snapshot taken at 18:00. Anyone who pays in the evening still gets a reminder the next morning.
--- comment lars
The reminder job now checks the open balance right before sending. The snapshot is only used to pick candidates.
=== PAY-247 | Strong customer authentication loop on iOS 17
@updated 2026-03-28T14:00:00.000+0000
On iOS 17 the 3-D Secure challenge opens, the customer approves in the bank app, and the checkout shows the challenge again. The return link loses the session because the in-app browser does not share cookies.
=== PAY-255 | Cash on delivery amounts missing from the courier settlement
@updated 2026-04-07T09:50:00.000+0000
Settlement for the week of 30 March does not contain the cash collected at the door for 214 parcels. Couriers handed in the money, but the parcels were closed by the bulk action, which skips the cash event.
=== PAY-262 | Move VAT rate table out of the application code
@updated 2026-04-16T11:05:00.000+0000
VAT rates are constants in the billing code, so a rate change needs a release. Finland changed its rate and we were two days late.

Load the rates from a table with a valid-from date.
=== PAY-270 | Fraud rule blocks every order from Luxembourg
@updated 2026-04-29T13:35:00.000+0000
Rule `geo_velocity_v2` scores every order from Luxembourg as high risk because the address provider places the whole country in one postal area.
--- comment priya
Excluded countries with fewer than ten postal areas from the velocity check and re-scored the blocked orders.
=== PAY-281 | Subscription renewals fail silently when the mandate was revoked
@updated 2026-05-12T10:40:00.000+0000
If a customer revokes the direct debit mandate at the bank, the renewal fails and nobody is told. The account stays active without payment.

- Mark the subscription as past due
- Tell the customer and offer another payment method
=== PAY-290 | Export of transactions for the auditor times out
@updated 2026-05-27T15:15:00.000+0000
Exporting a full year of transactions runs into the 60 second gateway limit. The auditor needs one file for the whole year.
--- comment lars
The export runs as a background job now and sends a download link by email when the file is ready.
