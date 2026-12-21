# RecallGuard — Two-Source Product Recall Verification

A GenLayer Intelligent Contract that verifies whether a specific
product model is under an active safety recall, corroborated by an
authority notice and the manufacturer's own recall page, with a
deterministic model-code containment proof and a re-verification
lifecycle for when the recall closes.

## Live deployment (StudioNet)

- Contract: `0x81197da4B338d5660c3f9431Ee999652D1292543`
- Explorer: https://explorer-studio.genlayer.com/address/0x81197da4B338d5660c3f9431Ee999652D1292543
- Deploy tx: `0xf0060a022d1af50ccb4f7423a1b49ffc6bdb52e10d4108002981241eb9398112`

## Why

"Is my unit recalled?" is answered by scattered notices: a
regulator page, a manufacturer page, marketplace warnings — often
with different model lists and no shared record. RecallGuard binds
one product model to both an authority source and a manufacturer
source and stores the consensus result on-chain, so anyone can
check the same record instead of re-reading two notices.

## Mechanism

1. **Register.** `register_recall(product, model_code,
   authority_url, manufacturer_url)` normalizes the model code and
   enforces in code that the two URLs are on **different hosts**.
2. **Verify.** `verify_recall(id)` renders both pages
   (`gl.nondet.web.render`, text mode). Two independent facts are
   checked:
   - **Deterministic containment:** the normalized model code must
     literally appear in each rendered page — computed in contract
     code on every validator's own render, not an LLM judgement.
   - **Consensus reading:** validators extract enum-only facts
     (`gl.nondet.exec_prompt`): is the recall active per authority,
     active per manufacturer, hazard class, remedy class. The
     payload is canonicalized and must match exactly
     (`gl.eq_principle.strict_eq`); no free text enters consensus.
3. **Deterministic verdict.** Both active + model in both pages →
   `CONFIRMED`; both active but model missing somewhere →
   `ACTIVE_UNMATCHED`; both inactive → `NO_RECALL`; disagreement
   or unknowns → `CONFLICTED`.
4. **Re-verify.** Anyone may `reverify_recall(id)`: if both sources
   now say the recall is over, the record flips to `CLOSED`; if it
   still holds, freshness is renewed. A recall status is therefore
   maintained, not a one-time screenshot.

## Live seed

Recall `0`: Anker PowerCore 10000, model `A1263`, checked against
the CPSC notice
https://www.cpsc.gov/Recalls/2025/More-than-One-Million-Anker-Power-Banks-Recalled-Due-to-Fire-and-Burn-Hazards-Manufactured-by-Anker-Innovations
and the manufacturer page https://www.anker.com/a1263-recall —
read it back with `get_recall("0")`.

## Calling it

Write: `register_recall`, `verify_recall`, `reverify_recall`.
View: `get_recall(id)`, `get_recall_count()`,
`list_recalls(offset, limit)`, `get_recall_checks(id)`,
`get_check_count()`. Ids are strings.

## Source

`recall_guard.py` — the exact code deployed above.
