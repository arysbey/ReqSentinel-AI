# Requirements Specification: Utility Bill Payments

Version 2.1 · Payments Platform · Owner: Bill Payments team · Status: approved

## 1. Scope

The service lets a customer pay utility bills (electricity, water, gas) from a current account. Tax and fine payments are excluded on purpose: they are specified in a separate document owned by the public-payments team.

Each requirement BP-n is covered by at least one row of the acceptance table in section 6.

## 2. Definitions

- Biller: a utility company registered in the biller directory.
- Payment: a single debit of the customer account in favour of one Biller.
- Fee: the charge defined in section 4.

## 3. Requirements

- **BP-1.** The system shall let a customer pay a bill to a Biller from the directory using the bill account number.
- **BP-2.** The system shall reject a Payment whose amount is below 1.00 EUR or above 5,000.00 EUR.
- **BP-3.** The system shall debit the customer the bill amount plus the Fee, and shall refuse the Payment if the available balance is lower than that sum.
- **BP-4.** A Payment in status COMPLETED shall not change status afterwards; a mistaken Payment is corrected by a new reversal operation linked to it.
- **BP-5.** The customer shall be able to download a receipt in PDF within 5 seconds after a Payment reaches status COMPLETED, in at least 99 % of cases measured over one calendar month.
- **BP-6.** A customer shall be able to schedule a recurring Payment with a frequency of weekly or monthly.
- **BP-7.** The system shall return at most 20 Payments per page in the payment history.

## 4. Fee

The Fee is 1.5 % of the bill amount, but not less than 0.50 EUR.

Examples: for a bill of 40.00 EUR the Fee is 0.60 EUR (1.5 % of 40.00), so the customer is debited 40.60 EUR. For a bill of 20.00 EUR, 1.5 % equals 0.30 EUR, which is below the minimum, so the Fee is 0.50 EUR and the customer is debited 20.50 EUR.

## 5. API

`POST /api/v1/bill-payments` creates a Payment.

| Request field | Type | Description |
|---|---|---|
| billerId | integer | Biller identifier from the directory |
| accountNumber | string | Bill account number |
| amount | string | Amount in EUR, decimal string such as "40.00" |

The response contains `amount` as an object {"value": "40.00", "currency": "EUR"}. The object form is intentional: the response also carries the `fee` in the same structure, and clients need the currency explicitly.

`GET /api/v1/bill-payments/{id}` returns 404 when the Payment belongs to another customer. This is deliberate so that the existence of other customers' Payments is not revealed.

Status codes: 201 Payment created; 400 validation error with a list of failed fields in the body; 402 insufficient funds; 404 Payment or Biller not found.

## 6. Acceptance criteria

| ID | Requirement | Scenario | Expected result |
|---|---|---|---|
| AC-1 | BP-1 | Customer pays 40.00 EUR to a listed Biller | Payment created, status 201 |
| AC-2 | BP-2 | Customer submits 0.99 EUR and 5,000.01 EUR | Both rejected with status 400 |
| AC-3 | BP-3 | Balance 40.50 EUR, bill 40.00 EUR | Rejected with status 402 because 40.60 EUR is required |
| AC-4 | BP-4 | Customer attempts to edit a COMPLETED Payment | No edit possible; reversal operation offered |
| AC-5 | BP-5 | 1000 completed Payments in a month | At least 990 receipts available within 5 seconds |
| AC-6 | BP-6 | Customer schedules a monthly Payment on the 15th | Schedule accepted and shown in the account |
| AC-7 | BP-7 | History with 45 Payments | Three pages: 20, 20 and 5 items |
