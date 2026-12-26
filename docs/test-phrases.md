# Test phrases and made-up data

All names and prices here are made up. Keep real voice notes in `recordings/`, which git ignores.
Today is Monday, 4 January 2027 in every example.

## Products
| Name | Also called | Unit | Price |
|---|---|---|---|
| Lime pickle | naranga achar | jar | 250 |
| Garlic pickle | veluthulli achar | jar | 280 |
| Sambar powder | sambar podi | pack | 180 |
| Rasam powder | rasam podi | pack | 150 |

## Customers
Nair aunty (also "Mrs Nair"), Suma, Rajan, Beena

## Starting orders
| Customer | Items | Due | How | Paid |
|---|---|---|---|---|
| Nair aunty | 3 lime pickle | 7 Jan | pickup | no |
| Suma | 2 garlic pickle | 4 Jan | delivery | yes |
| Rajan | 1 sambar powder | 4 Jan | pickup | no |
| Beena | 2 lime pickle, 1 garlic pickle | 2 Jan | delivery | yes |

Totals: 750, 560, 180, 780. Not paid: 930.

## What should happen
| She says | Result |
|---|---|
| 3 lime pickle for Nair aunty, pickup on the 7th | Order, Thu 7 Jan, 750 |
| Mrs Nair wants 2 garlic, deliver tomorrow | Same customer, Tue 5 Jan, 560 |
| 2 lime pickle for Suma | Asks which day |
| 5 jars for Rajan on Friday | Asks which product |
| 1 mango pickle for Beena tomorrow | Says mango pickle is not in the list |
| 2 lime pickle for Latha on Saturday | Offers to add Latha |
| Remind me to buy 1 kg red chillies tomorrow morning | Reminder, Tue 5 Jan, 08:00 |
| Who still has to pay me? | 930, from Nair aunty and Rajan |
| How much did Suma buy this month? | 560, from 1 order |
| How much lime pickle did I sell? | Money and jars, with the right orders lit up |
| What's the weather? | Says what she can ask |

Say each one in Malayalam, and in Malayalam mixed with English, as well as in English.
Also test with kitchen noise.
