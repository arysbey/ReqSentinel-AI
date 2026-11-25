# Requirements Specification: Public Library Loan Management

Version 1.0 · Owner: Library Services IT · Status: approved for implementation

## 1. Scope

This document specifies how readers borrow, renew and return printed items. Digital lending and inter-library transfers are out of scope on purpose: they are covered by a separate programme.

Every requirement LN-n has at least one row in the acceptance table of section 5.

## 2. Glossary

- Reader: a person holding an active library card.
- Item: a physical copy of a book or periodical identified by an inventory number.
- Reference item: an item flagged in the catalogue as "reading room only".

## 3. Requirements

- **LN-1.** The system shall allow a Reader to borrow up to 5 Items at the same time.
- **LN-2.** The standard loan period shall be 21 calendar days, counted from the date of issue.
- **LN-3.** A Reader may renew an Item at most 2 times; each renewal extends the due date by 21 calendar days.
- **LN-4.** The system shall refuse to lend a Reference item and shall display the reason "reading room only".
- **LN-5.** For an overdue Item the system shall charge a fine of 0.20 EUR per calendar day, not exceeding the replacement price of the Item.
- **LN-6.** The system shall block new loans for a Reader whose unpaid fines exceed 10.00 EUR.
- **LN-7.** The system shall return the result of a catalogue search within 2 seconds for at least 95 % of queries under a load of 50 concurrent users.
- **LN-8.** The system shall not store the Reader's national identity number; the library card number is used as the only identifier.

## 4. Worked examples

An Item issued on 1 March with no renewals is due on 22 March (21 days later). With two renewals the latest possible due date is 63 days after issue (21 + 2 × 21).

An Item returned 5 days late produces a fine of 5 × 0.20 = 1.00 EUR.

## 5. Acceptance criteria

| ID | Requirement | Scenario | Expected result |
|---|---|---|---|
| AC-1 | LN-1 | Reader with 5 active loans requests a sixth Item | Loan refused |
| AC-2 | LN-2 | Item issued on 1 March | Due date shown as 22 March |
| AC-3 | LN-3 | Reader requests a third renewal | Renewal refused |
| AC-4 | LN-4 | Reader requests a Reference item | Loan refused, message "reading room only" |
| AC-5 | LN-5 | Item returned 5 days late, price 12.00 EUR | Fine 1.00 EUR |
| AC-6 | LN-6 | Reader with 10.01 EUR of unpaid fines requests an Item | Loan refused |
| AC-7 | LN-7 | 50 concurrent users, 1000 queries | At least 950 queries answered within 2 seconds |
| AC-8 | LN-8 | Reader record is inspected in the database | No identity number field exists |
