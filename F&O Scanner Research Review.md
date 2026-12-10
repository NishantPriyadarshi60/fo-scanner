# F&O Scanner Research Review

Dec 9, 2026 · @Nishant Priyadarshi

## The direction engine barely uses OI

The Options Analysis Research and Cursor Implementation Guide (version 1.0) is strong on data handling, but its direction engine should not be built as written.

| Positioning state | Call vote | Put vote |
| --- | --- | --- |
| Long buildup (premium up, OI up) | Bullish | Bearish |
| Short covering (premium up, OI down) | Bullish | Bearish |
| Short buildup (premium down, OI up) | Bearish | Bullish |
| Long unwinding (premium down, OI down) | Bearish | Bullish |

The vote follows only whether the premium rose or fell, flipped for puts. OI only decides whether a contract gets to vote.

In a simulation with random OI changes on theoretical option prices, the chain vote matched the index move in 99.99% of its bullish or bearish readings. This was synthetic data, not market data.

"Aligned bullish" therefore counts price about three times: price structure, futures vote and chain vote.

**Proposed fix (untested):** give price one vote, then test these OI features against price alone.

- **OI imbalance:** put OI added minus call OI added, near ATM.
- **Writer or buyer led:** where OI rises, remove the spot effect from the premium change. A result below the band's typical value suggests writing; above suggests buying.

## Other changes to the spec

| Gap in the spec | Change |
| --- | --- |
| No mention of the 7 December 2026 timing and settlement rules | F&O trades until 3:45 pm, but expiring index contracts stop at 3:30 pm. Index expiry settles on the 3:00 to 3:30 pm VWAP of constituent stocks ([Kotak Neo](https://www.kotakneo.com/news/regulations/nse-new-closing-auction-and-f-and-o-trading-rules-from-7-december/)) |
| Sensex is missing | Add **after Nifty recorder works** (Bank Nifty second). Not day-one |
| Assumes about 12.8 seconds to refresh four chains | Dhan's option chain docs allow different underlyings and expiries concurrently every 3 seconds. This comes from a search excerpt, so confirm it with a live test |
| Redis, leader leases, outbox and four processes | Too much for one private user. Start with one collector and Postgres |
| Buy versus sell testing needs historical bid/ask | Record it yourself. Until then, show scenario P&L without probabilities |

## Keep as is

- Separate timestamps for price and OI, and never treating missing data as zero.
- The max pain method. Its worked examples calculate correctly.
- No invented win probabilities.

## Build first

Build the recorder, buildup labels and max pain first. Every session you don't record is bid/ask data you won't have for testing.

Run it with your Dhan Data API token, kept in a local `.env` file and never pasted into a chat.

Sources: [Dhan option chain docs](https://dhanhq.co/docs/v2/option-chain/) (search excerpt only), [Kotak Neo on the NSE rule change](https://www.kotakneo.com/news/regulations/nse-new-closing-auction-and-f-and-o-trading-rules-from-7-december/).
