# Demo video script (60–90 s)

For #33. Record on the deployed site after a fresh `scripts/ingest.py data/sample-docs` and `scripts/seed_live_data.py data/seed`. Screen only, 1280×800, browser zoom 110 %, captions instead of a voice-over. Everything shown is the fictional Yeti Ridge Treks data.

| # | Time | Screen | Do | Caption |
|---|---|---|---|---|
| 1 | 0–8 s | Home page | Scroll past the hero to a trek card, open the chat widget | *A trekking agency's site with a document Q&A chatbot* |
| 2 | 8–20 s | Chat | Ask **"How high does the Annapurna Base Camp trek go?"** → answer with 4,130 m; open the source | *It answers only at confidence 100, and every answer shows its source* |
| 3 | 20–30 s | Chat | Ask **"Can I fly a drone on the Everest Base Camp trek?"** → fallback with the contact line and related questions | *Not in the documents → a helpful fallback, never a guess* |
| 4 | 30–45 s | `/admin` (signed in) → Review queue | The drone question is at the top (most asked); open it: no draft, the reason "no relevant context" | *Every question is logged privately and grouped by meaning, most asked first* |
| 5 | 45–55 s | Group page | Type a short answer, **Approve answer** | *The owner approves an answer once: it becomes a verified answer* |
| 6 | 55–62 s | Chat | Ask **"Are drones allowed at EBC?"** (a paraphrase) → the verified answer | *Same question, new words: answered* |
| 7 | 62–75 s | Admin → Live data → Trek prices | Edit `abc`: price_usd 950 → 990, save; ask **"How much is the ABC trek?"** → USD 990 "as of" today | *Prices come from live data: change it once, every answer follows* |
| 8 | 75–85 s | Admin → Reports, then Insights | Live report sections; Evaluation tab with the latest run | *Measured accuracy and what customers really ask* |

Before recording:

- Ask the drone question 2–3 times from different sessions first, so it heads the review queue.
- Check step 2 answers on the deployed models (an answer below 100 shows the fallback instead).
- Undo step 5 and 7 afterwards (retire the verified answer, price back to 950), or re-seed.

The README embeds the video as a GIF of steps 2, 3, 5 and 7 (≤ 8 MB) and links the full video.
