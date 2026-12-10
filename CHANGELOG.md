# Changelog

Copyright (c) 2026 Reallexi LLC. All rights reserved.

## 1.4.29 — 2026-12-09

- Governance: every trained text and code model is governed by the Reallexi Ethics rules group. The training form inspects the rules a base model already carries (chat templates, model cards, use policies, licenses, token filters) so each one can be kept or removed.
- A dedicated Governance tab approves each policy and each model and keeps an audit trail. Publishing, download, export and prompt API serving stay blocked until both approvals stand.
- A verified, unlocked admin can add rules, edit or reset the shipped rules, and approve or suspend every plugin and theme from the Governance tab. A suspended extension's hooks, routes, pages and workers stop until it is approved again.
- The installation owner controls which rules are locked with `REALLEXI_ETHICS_LOCKED_RULES` (`default`, `none`, or a list of rule ids) and can edit rules by hand in `backend/data/governance/ethics_rules.json`.
- New Training can run on the local backend or its peer backend, and continue a trained base produced by the other runtime through a shared artifact directory.
- Text and code training can upload a whole dataset folder and shows the files and row count before submission.
- Model Surgery supports Phi-3 checkpoints, streams expansion shards, checks generated text before a candidate is listed, accepts JSON and JSONL healing data, and retries verification on CPU memory and disk when a GPU allocation fails.
- Smart full-model training can keep gradients and optimizer state in bounded disk chunks and resume mid-accumulation. Recovery stops when a trained base artifact is missing instead of fetching a different model.
- The image studio's diffusers runtime and GPU detection work on CUDA 12.8 (RTX 50-series) Docker builds.

## 1.4.28 — 2026-11-24

- Enterprise Learning Studio can download and import versioned JSON prompt packs. A pack can mix ordinary requests, verifiable reasoning summaries, coding tasks and recorded tool calls and results.
- Reviewed examples can extend a compatible Studio dataset. The result is a new trainable version with the original and newly accepted rows.
- Enterprise Admins can select a server-configured online Chat Completions teacher for text and supported image requests. The Studio asks before sending session inputs to the configured provider.
