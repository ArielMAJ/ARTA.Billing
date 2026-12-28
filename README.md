# ARTA.Billing

Plans, payments, coupons and referrals of any ARTA project.

Only the servers of a project call it, each project with its own key. It knows what an owner (such as a company) pays for, and tells [ARTA.Credits](https://github.com/ArielMAJ/ARTA.Credits) what it can spend. What a limit is, who is an admin and what people read stay in the project. The money goes through Stripe, behind an interface that lets another gateway take its place.

How the parts fit together: [docs/architecture.md](docs/architecture.md).

## What can be chosen

All of it in one document for each project, with `PUT /offer`, without a deploy:

| Field | What it does |
| --- | --- |
| `mode` | `on`; `subscribers`, when who has a plan goes on and nobody else can begin one; or `off` |
| `gateway` | For who begins from now on. Who has a plan stays where it is |
| `plans` | Each one with its `prices` in cents for 1 and 6 months, its `limits` (which only the project understands), and `week` and `session`: how many times `week_credits` the owner has in a week, and one person in 5 hours. Exactly one has no prices, and is the free one |
| `packs` | Credits that are bought once, only by who has a plan. They last `bought_days` |
| `trial_days`, `invited_trial_days` | Before the first payment. Once for each owner, person, document, email, browser and card |
| `referral_percent`, of each plan | What who invited pays less while that plan is paid, up to `most_referral_percent` |
| `referral_credits` | For who invited, for each month that was paid |

Who already pays keeps the price that it had. `number` is the one of the version that was being changed, so that two people don't undo what the other did.

## What happens with the credits

- The first payment of the first plan gives one more week of it as a bonus, which lasts `bonus_days`. Paying six months at once gives another one.
- The limits of the AI are the ones of the plan since the trial, and leaving in the trial ends them. A card that already had a trial ends the new one at once, without any charge, and the plan can still be paid without a trial.
- Who already had a trial is recognized by the hashes of its person, document, email (without the dots of Gmail and what comes after a `+`), browser and cards. `looks` (the device and its network) only warns in the backoffice, as two people can be the same.
- With `prices_usd` in every plan and `price_usd` in every pack, who isn't in Brazil sees and pays dollars. The app says the country. Who has a plan stays with its currency, wherever it goes. Adaptive Pricing, in the settings of Stripe, lets people pay in their own currency.
- A payment of someone invited counts after `referral_wait_days`, if it wasn't given back.
- Coupons and referrals don't add up: the largest one is used, in each payment.

## Requests of a project

With the header `API-KEY`.

| Request | What it does |
| --- | --- |
| `GET /plans` | What is sold |
| `GET /owners/{owner}` | Its plan with the limits, the next payment and who it invited |
| `PUT /owners/{owner}` | Who it is (`person`, `document`) and who invited it (`code`) |
| `POST /owners/{owner}/checkout` | The address where to pay for a plan. With `pays_now`, there is no trial |
| `POST /owners/{owner}/checkout/close` | Closes that address, or says `ALREADY_HAS_PLAN`. Call it before deleting an owner that never paid |
| `POST /owners/{owner}/credits` | The address where to buy a pack |
| `POST /owners/{owner}/coupon` | If a coupon is good for a plan |
| `POST /owners/{owner}/change`, `/cancel`, `/resume`, `/start` | Another plan (a larger one, or for longer, pays the difference now, and the others use what was already paid), leaving when what was paid ends, going back, and ending the trial now |
| `POST /owners/{owner}/portal` | Where to change the card and see the receipts |
| `GET /owners/{owner}/payments` | What it paid |

## Requests of the backoffice

With a key whose hash is in `ADMIN_KEYS_SHA256`, and `X-PROJECT` with the project: `/offer`, `/coupons`, `/subscribers`, `/overview`, and without it `/projects`, to register one and change its keys.

## Security

- `POST /webhooks/{gateway}` is the only address that someone else calls. Nothing is done without the signature of the gateway, and what it says is asked again to the gateway instead of believed.
- No card, name or email is kept. Documents, people and cards are only recognized by a hash with `HASH_KEY`.
- On Vercel, everything stays behind its protection. Each caller has a Protection Bypass for Automation secret of its own. The one of the gateway goes in the address of the webhook, as `?x-vercel-protection-bypass=`, as it can't send a header.

## Run it

`make up` starts it with its database at http://localhost:3006/health. To change it: `make install`, `make test-database` once, and `make check`.

The settings are in [.env.example](.env.example), with what each one does. In Stripe, the webhook goes to `/webhooks/stripe` with the events that are in `EVENTS`, in `src/gateways/stripe.py`.

At each new payment, whoever takes care of the platform gets an email with all of it, sent by ARTA.Notifications (`NOTIFICATIONS_URL` and its key). `PUT /alerts` turns it off and on, which is a page of the backoffice. Who paid is asked to Stripe at that moment and isn't kept here.

When a trial begins, the person gets an email with until when it is free, what is paid then and where to cancel, as the companies of the cards ask. For it, the app sends its name (`app`) and the page of its plan (`plan_url`) in the checkout.

One account of Stripe serves every project, so the statement of the card says which one it was: `ARTA GESTAO` in a subscription and `ARTA* GESTAO` in credits, from the id of the project. For the second one, the shortened descriptor of the account has to be `ARTA`.

## Releases

Branches go to `dev`, and `release/x.y.z` goes from `dev` to `main`, which is production, on Vercel. The version is in `pyproject.toml` and in `src/config/env.py`. After changing `uv.lock`, run `make requirements`.
