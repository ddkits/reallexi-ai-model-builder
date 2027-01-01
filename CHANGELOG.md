# Changelog

Copyright (c) 2026 Reallexi LLC. All rights reserved.

## 1.4.33 — 2027-01-01

- Model Surgery keeps a held-out split for evaluation, and a job whose worker process id was reused by another program is reported as stopped instead of running.
- Models built by Admin extensions appear in Trained Models next to fine-tuned models, so they can be tested, retrained as a new job and reused as a base model.
- Extension training workers resume a crashed training stage from their last save point and retry before they report a failure.
- Extension jobs and their models live in one shared store, so a model trained on the local Docker runtime or the peer GPU runtime is listed and reused by both.

## 1.4.32 — 2026-12-26

- The Governance workspace and its approval controls are part of the free community profile. Approving policies and models needs an unlocked local Admin session, not a paid capability.
- The Governance tab starts the local Admin session automatically when the installation allows it, and explains when the local API needs a restart to load the Governance routes.
- The image, voice, video and 3D studios show where to put input files on Windows, macOS or Linux and which path to type. Input fields also accept the full path on your own computer.

## 1.4.31 — 2026-12-21

- Lexi Studio jobs that fail or are cancelled can be retried as a new job from the Jobs tab, and image LoRA training resumes from its last checkpoint instead of starting over. The parent job and its artifacts are left unchanged.
- Lexi image training saves a resumable checkpoint periodically, on cancellation and before it stops on an error. It recovers from GPU memory faults caused by other programs sharing the GPU, including cuBLAS workspace allocation failures, by reducing the micro batch and retrying.
- A failed Lexi job now reports the error and a recovery hint in its status, and the Jobs tab shows each job's worker log.

## 1.4.30 — 2026-12-21

- Test & Compare in Trained Models compares trained outputs against the locally available original checkpoint and additional trained models with shared generation settings.
- Text and code exports include a portable comparison page and local inference launcher, training examples, before/after evaluation, progress charts, and downloadable benchmark results with manual quality ratings.
- Hugging Face model cards and static Spaces link to portable tests, show training evidence and distinguish training-source measurements from independent benchmarks.
- The local Hugging Face workspace shows repository inventory, card previews, model details, and evaluation-file downloads in one place.
- Update frontend and Pages dependency locks to audited patch releases.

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
