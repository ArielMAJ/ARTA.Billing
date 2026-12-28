# Architecture

From the outside to the inside, in the levels of the [C4 model](https://c4model.com). A change that makes one of these diagrams wrong also changes the diagram, in the same pull request.

## 1. Context

```mermaid
flowchart LR
    project["Server of a project<br/><i>such as ARTA.Gestao.API</i>"] -->|"its key: plans, checkout, change"| billing["ARTA.Billing<br/><i>FastAPI, this repository</i>"]
    backoffice["ARTA.Backoffice"] -->|"the key of who takes care of all"| billing
    billing -->|"allowance and credits that end"| credits["ARTA.Credits"]
    billing -->|"customers, checkouts, discounts"| stripe["Stripe"]
    stripe -->|"webhooks, signed"| billing
    person(["Person"]) -->|"pays in its pages"| stripe
    billing --> database[("PostgreSQL")]
    billing -->|"counts requests"| redis[("Redis")]
```

## 2. Components

```mermaid
flowchart TD
    request(["Request"]) --> protection["middleware/protection<br/><i>limits and headers</i>"]
    protection --> owners["entrypoints/owners<br/><i>of a project</i>"]
    protection --> admin["entrypoints/admin<br/><i>of the backoffice</i>"]
    protection --> webhooks["entrypoints/webhooks<br/><i>of the gateways</i>"]
    owners --> billing["services/billing"]
    webhooks --> billing
    admin --> offers["services/offers"]
    admin --> coupons["services/coupons"]
    billing --> offers
    billing --> coupons
    billing --> referrals["services/referrals"]
    billing --> who["services/owners<br/><i>who already tried it</i>"]
    billing --> gateways["gateways/base<br/><i>the interface</i>"] --> stripe["gateways/stripe"]
    billing --> credits["services/credits<br/><i>ARTA.Credits</i>"]
```

## 3. From choosing a plan to having it

```mermaid
sequenceDiagram
    participant Person
    participant Project
    participant Billing
    participant Stripe
    participant Credits as ARTA.Credits
    Person->>Project: this plan
    Project->>Billing: checkout
    Billing->>Billing: lock of the owner. Coupon, and if it already had a trial
    Billing->>Stripe: closes the last page, opens another
    Billing-->>Person: the address, by the project
    Person->>Stripe: pays
    Stripe->>Billing: something happened to this subscription
    Billing->>Stripe: how is it now?
    Billing->>Billing: saves it
    Billing->>Credits: allowance, session and bonus
    alt ARTA.Credits doesn't answer
        Billing-->>Stripe: 503, and nothing is saved
        Note over Stripe,Billing: It says it again, for three days
    else
        Billing-->>Stripe: ok
    end
```

What arrives is never believed: it only says what to ask. So the order doesn't matter, and repeating it changes nothing.

## 4. The discount of each payment

Stripe makes the payment about one hour before charging it, and says so. At that moment the largest between the coupon and the referrals goes in it. Nothing has to run by itself: who invited others, and who stopped paying, are counted right then.

## 5. One trial for each person

```mermaid
flowchart LR
    asks["Someone chooses a plan"] --> known{"Person, document, email or<br/>browser that had a trial?"}
    known -- yes --> pays["Pays today, without a trial"]
    known -- no --> stripe["Page of Stripe, with a trial"]
    stripe --> card{"Card that had a trial?"}
    card -- no --> trial["The trial begins"]
    card -- yes --> ends["It ends at once, nothing is charged,<br/>and the app says why"]
    ends --> pays
```

The card is only known after the page of Stripe. Only hashes are kept, with a key that isn't in the database.

## 6. Data

| Table | What it has |
| --- | --- |
| `projects`, `project_keys` | What was registered. Of a key there is only the hash |
| `offers` | What each project sells. One line for each change, and the last is in use |
| `owners` | Its code, who invited it, who it is in each gateway, and hashes to recognize it. The ones of its devices only warn |
| `refused_trials` | Who tried to have a second trial, and by what it was recognized |
| `subscriptions` | As the gateway has them. Only one that didn't end for each owner |
| `payments` | What was paid, and if it was given back |
| `coupons`, `coupon_uses` | A use is kept for some minutes while someone pays |
| `gifts` | Which credits were already sent |
| `events` | Which webhooks were already done |

## 7. From a change to production

```mermaid
flowchart LR
    branch["Branch"] -->|"pull request, tests"| dev
    dev -->|"release pull request"| main
    main --> vercel["Vercel"]
    main --> tag["Tag and GitHub release"]
```
