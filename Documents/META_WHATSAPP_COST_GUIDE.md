# WhatsApp Business Platform Cost & Architecture Guide

> **Reference:** Meta WhatsApp Business Platform Pricing (effective October 1, 2026; upcoming FX/rate card updates effective January 1, 2027).  
> **Applies to:** `whatsapp-crm-warranty-zero-cost` (Zero-LLM / Zero-RAG `StandardBot` + Automated Warranty & Occasion Reminders).

---

## 1. Executive Summary: How We Minimized Your Cost

By removing third-party LLM/RAG calls and avoiding Meta Business Agent, our system eliminates all AI token billing and relies only on Meta's lowest-cost per-message categories:

| Cost Component | Old AI / RAG / Meta Business Agent Stack | Our Zero-Cost Stack (`StandardBot`) |
| --- | --- | --- |
| **Inbound customer messages** | `$0` (Meta never charges for user → business) | **`$0`** |
| **3rd-party LLM / RAG API** | `~$20–$90+` / 1,000 msgs (plus infra/embeddings) | **`$0`** (removed) |
| **Meta Business Agent** | `$2.00 / 1M tokens` (`~4–5¢ USD` / msg; `$40–$50` per 1,000 msgs) | **`$0`** (not used) |
| **Customer-initiated replies (≤1,000/mo)** | Charged per token (if MBA) or free up to 1,000 (if Service) | **`$0`** (Meta's **1,000 free Service messages/month** per phone number) |
| **Customer-initiated replies (>1,000/mo)** | Charged per token or Service rate | Fixed **Service** rate per delivered message (from 1,001st msg onward) |
| **Automated warranty / expiry reminders** | **Utility** template rate per delivered message | **Utility** template rate per delivered message (volume tiers apply) |
| **Promotional broadcasts** | **Marketing** template rate per delivered message | **Marketing** template rate per delivered message |

> **Delivery-only billing:** Meta only charges when a message is **delivered** (not when sent/failed).

---

## 2. How Each Feature in Our App Maps to Meta's 5 Categories

Meta's pricing has 5 categories: **Marketing**, **Utility**, **Authentication** (template messages) and **Service**, **Meta Business Agent** (non-template messages inside a 24-hour Customer Service Window).

| App Feature | Meta Message Type | Meta Category | When Charged |
| --- | --- | --- | --- |
| **StandardBot Replies** (Welcome menu, "What our business does", Live Offers fetch, Shop Hours, Laptop Stock, Repair/Status replies inside 24h CSW) | Non-template (`text` / interactive) | **Service** | **Free for first 1,000 delivered/month** per phone number (`subtype: free_tier`). Charged per published Service rate starting at message **1,001**. |
| **Warranty & Expiry Reminders** (`10`, `7`, `4`, `1`, `0` days remaining, or custom expiry occasions sent proactively) | Template (`"type": "template"`) | **Utility** | Charged per delivered message at your market's **Utility** rate. Monthly **volume tiers** apply across your business portfolio. |
| **Promotional Broadcasts** (Bulk offers/campaigns sent outside a 24h window) | Template (`"type": "template"`) | **Marketing** | Charged per delivered message at your market's **Marketing** rate. |
| **Meta Business Agent** | — | — | **Not used (`$0`)** |
| **Authentication (OTP)** | — | — | **Not used (`$0`)** |

---

## 3. When Meta Does NOT Charge (`$0`)

1. **All User → Business Messages:** Incoming WhatsApp messages from customers are always free.
2. **First 1,000 Service Messages / Month (per business phone number):**
   - Resets monthly at **12:00 AM** in your Messaging account timezone (unused messages do not roll over).
   - Webhook pricing object shows `"billable": false`, `"type": "free_customer_service"`, `"subtype": "free_tier"`.
   - From the **1,001st** Service message onward in that month, `"type"` changes to `"regular"` and `"billable": true` (billed at the market's Utility/Service rate; no volume tiers for Service).
3. **Free Entry Point (FEP) Window (up to 7 days):**
   - If a customer clicks a **Click-to-WhatsApp Ad** (Android/iOS) and you reply within 24 hours, **Marketing, Utility, Authentication, and Service** messages to that user are **free for up to 7 days** from your reply.
   - *(Note: Meta Business Agent messages would still be charged inside an FEP window — another reason `StandardBot` saves money.)*

---

## 4. Cost Comparison: AI Agent vs. Our `StandardBot`

Using Meta's published benchmark (1,000 customer-initiated AI replies in Brazil):

- **Meta Business Agent:** `~20k–25k tokens/msg` @ `$2.00 / 1M tokens` = **`~$40 – $50`** per 1,000 messages.
- **3rd-Party High-Complexity AI + Service Delivery:** `~9¢` AI + `0.68¢` delivery = **`~$97`** per 1,000 messages.
- **Our `StandardBot` (Zero-LLM + Service):** **`$0`** for the first 1,000 delivered replies/month (and only Meta's fixed per-message Service rate after 1,000, with `$0` AI token cost).

For **automated warranty/expiry reminders** (e.g., `7 days`, `4 days`, `1 day` before expiry):
- You only pay Meta's **Utility** template rate per delivered reminder in the recipient's market (e.g., India `+91` rate card in INR).
- Sending across multiple Messaging accounts in the same Business Portfolio automatically aggregates toward **monthly Utility volume tiers** for lower per-message rates.

---

## 5. Billing & Compliance Checklist (2026–2027)

1. **Add a Payment Method in Meta Billing Hub:**
   - Required as of October 1, 2026 so Service messages continue delivering beyond the 1,000/month free tier.
2. **India Billing Localization (INR Migration):**
   - If your Sold-To country in Billing Hub is **India**, ensure all Messaging accounts in your portfolio are migrated to **INR** by **December 31, 2026** (non-INR accounts stop delivering as of **January 1, 2027**).
   - *(Brazil accounts must migrate to **BRL** by June 30, 2027.)*
3. **Check Your Exact Market Rate Card:**
   - Rates depend on the recipient's country calling code (39 standalone markets such as India `+91`, UAE `+971`, UK `+44`, plus 8 regional groups such as North America `+1`).
   - Meta updates rate cards at most quarterly (Jan 1, Apr 1, Jul 1, Oct 1), with INR/USD/IDR FX adjustments taking effect **January 1, 2027**.
4. **Track Real-Time Spend via Webhooks & Analytics:**
   - Monitor status webhooks for `pricing.category` (`service`, `utility`, `marketing`) and `pricing.subtype` (`free_tier` vs `regular`), or query Meta's `pricing_analytics` endpoint.
