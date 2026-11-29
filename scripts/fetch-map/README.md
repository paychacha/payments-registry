# Which method each provider entry is

One file per provider that has a parser in [`../fetch.py`](../fetch.py). [`../refresh.py`](../refresh.py) reads them to turn the entries on a provider's pages into its `coverage`.

```yaml
pix: pix                          # the entry "pix" on the provider's pages is data/methods/pix.yaml
pix-automatico: pix               # so is this one: a second flow of the same method
girocard: {exclude: in_person_only, note: "..."}
riverty: {method: riverty, countries: {SZ: CH}, note: "..."}   # the page states a country wrongly
```

The key is the id `fetch.py` gives an entry: mostly its name in lowercase with hyphens, for PayerMax the code its list uses. These ids are the parsers' own and are not part of the registry's data.

## When refresh reports a new entry

An entry with no line is left out of the data until it has one. Decide which of these it is:

- **A method the registry has**, under another spelling or as another flow: add `entry-id: method-id`. Add the provider's spelling to the method's `aliases` if it is a name payers would see.
- **A method the registry does not have**: add `data/methods/<id>.yaml` first, then the line.
- **Not something the registry holds**: add `entry-id: {exclude: <reason>, note: <why>}`.

## How to decide

The rule is the one in [CONTRIBUTING.md](../../CONTRIBUTING.md): a method is what the payer holds.

- **One instrument, several flows or channels, is one method.** Pix, Pix Automático and Pix via Open Finance; OVO and OVO Recurring; a bank's ATM, internet banking and mobile banking entries.
- **Two instruments that share a name are two methods.** LINE Pay in Japan and Rabbit LINE Pay in Thailand; HiPay in France and HiPay in Mongolia; WeChat Pay and WeChat Pay HK. A provider's entry goes to the one its countries point at.
- **The method is the payment product, not the institution behind it.** Kasikorn Bank's entries are K PLUS; Vodacom's are M-Pesa; Bangkok Bank's are Bualuang mBanking. Mobile money is named by operator on some pages and by product on others.
- **A name that says nothing gets its meaning from the page.** dLocal's "Virtual accounts" is the Indonesian virtual account; PayerMax's `TNG` is Touch 'n Go.

## What is left out

| `exclude` | Meaning |
| --- | --- |
| `in_person_only` | Works only at a terminal or a counter. |
| `payout_only` | Sends money out; cannot take a payment. |
| `discontinued` | The provider's page marks it as no longer offered. |
| `bundle` | A provider's package of several methods that are also listed one by one. |

Three kinds are left out by the parsers themselves and need no line: Nuvei entries that only pay out, Adyen entries whose only channel is in person, and Adyen entries marked as no longer available. Cash vouchers (OXXO, convenience stores) are ordered online and paid in person, so they stay.

## Correcting a page

When a provider's page states a payer country that is plainly wrong, a line can replace it, with a note that says how this is known:

```yaml
riverty: {method: riverty, countries: {SZ: CH}, note: "Nuvei's Riverty page flags Swaziland where ..."}
```

Use `null` in place of the right code to drop a country. Without such a line the next refresh would put the page's mistake back.
