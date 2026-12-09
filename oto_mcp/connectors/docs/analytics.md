## prerequisite — sign in with Google and authorize Google Analytics

from this card, click **connect**: Google asks you to authorize **Google Analytics read access only** (scope `analytics.readonly`) on the account you choose. the Google account itself (address, token) is carried by the **Google account** connector — one account can authorize several services, one service at a time, without re-authorizing the others.
- pick the Google account that is a user of your GA4 accounts: the tool sees exactly the accounts and properties **that Google user** can open in GA4 — an agency address that is Viewer on many client accounts reads them all, with nothing to add on the clients' side
- **read-only**: reports, realtime, metadata and key events are read; nothing is ever written to GA4
- no key, no service account to add to each property: the access is your own, and is cut off by removing the app from your Google account (myaccount.google.com > Security > Third-party connections), by disconnecting the card, or by removing that user in GA4
- several Google accounts: the tool acts on the one the call names with `_account=<email>` (the tool's `account=<email>` is the same choice — two different addresses are refused), otherwise the one the project pins, otherwise the default; `google_accounts` tells which ones have authorized Google Analytics
- the other way in, for an org whose agents must all read the same properties without anyone's Google account: the **Google Analytics 4** card (service account added as a Viewer)

## usage — read a GA4 property's audience and events

`analytics(op=…)`: `properties`, `report`, `realtime`, `metadata`, `key_events` — the same arguments and answers as the service-account tools `ga4_properties`, `ga4_report`, `ga4_realtime`, `ga4_metadata` and `ga4_key_events`.
- "which properties can I read?" → `analytics(op="properties")`; `include_streams=true` adds the streams (website, measurement ID `G-…`)
- "events over the last 30 days" → `analytics(op="report", property="123456789", metrics=["eventCount"], dimensions=["eventName"], order_by=["-eventCount"])` — without dates, the last 30 full days
- "sessions by channel in September" → `analytics(op="report", property=…, metrics=["sessions"], dimensions=["sessionDefaultChannelGroup"], start_date="2026-09-01", end_date="2026-09-30")`
- "who is on the site right now?" → `analytics(op="realtime", property=…, dimensions=["country"])`
- "which dimensions and metrics exist?" → `analytics(op="metadata", property=…)`, or `search="revenue"`
- "which conversions are tracked?" → `analytics(op="key_events", property=…)`

## note — read a GA4 figure without getting it wrong

- names are the **API names** (`activeUsers`, `sessionDefaultChannelGroup`), not the labels of the GA4 interface
- `metadata` in a report's response carries GA4's warnings: `samplingMetadatas`, `subjectToThresholding`, `dataLossFromOtherRow` — to mention alongside the figures
- a property you expect but don't see = your Google user has no access to it in GA4: a GA4 administrator adds it (Admin › Access management), at the account level to cover all its properties
