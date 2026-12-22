# Reallexi AI Model Builder Public Package

[![Version](https://img.shields.io/badge/version-1.4.31-blue)](package.json)
[![License](https://img.shields.io/badge/license-Apache--2.0-informational)](LICENSE)
[![Guidelines site](https://img.shields.io/badge/guidelines-llm.reallexi.io-6d28d9)](https://llm.reallexi.io)

Copyright (c) 2026 Reallexi LLC. All rights reserved.

AI Model Builder is a Reallexi LLC project for preparing data, training and
evaluating models, managing run history, and using completed artifacts. This
public repository is the community launcher, public documentation, and
extension proposal surface. The application source is not distributed here.

* Guidelines: https://llm.reallexi.io
* Public repository: https://github.com/ddkits/reallexi-ai-model-builder
* Release notes: [Changelog](CHANGELOG.md)
* Learning Studio: [Download an example prompt pack](examples/learning-prompt-pack.example.json)
* Sponsor: https://github.com/sponsors/ddkits

## Why Reallexi

| Capability | Manual fine-tuning | Hosted platform | Reallexi |
| --- | --- | --- | --- |
| Large training targets | One long run or custom orchestration | Provider-specific workflow | Bounded, non-overlapping phases |
| Interrupted work | Operator rebuild and checkpoint judgment | Depends on provider retention | Same-window checkpoint recovery |
| Artifact identity | Naming and metadata by convention | Often tied to one platform | Explicit adapter, full-model, GGUF, and lineage proof |
| Model custody and portability | Depends on each script | Uploaded to the service | Clear artifact lineage with user-controlled project files |
| Cost model | Engineering time plus local compute | Usage-based compute and storage | Free local core; optional capability products |

Every training run also captures a before/after sample report and a
training-loss diagram automatically, so a finished model card shows concrete
evidence of what the run changed, not just a loss number. See
[Model artifacts and downloads](docs/MODEL_ARTIFACTS.md).

## Quick Start

```sh
npm run setup
npm run project
```

`npm run setup` checks Node.js, Docker, Docker Compose, local configuration,
and registry authentication. `npm run project` validates the launcher before
starting the complete runtime.

The launcher uses this release's image tags by default. If an earlier setup
wrote image overrides into your local environment file, remove those overrides to
follow the release defaults. Keep any image tags you intentionally pin.

### Model Surgery

The free community extension expands and optionally heals supported Llama,
Qwen2, and Phi-3 checkpoints. Smart resource planning uses available memory
and local storage so a workstation can handle larger supported checkpoints.
Open **Extensions → Model Surgery** to create one.
In **Trained Models**, filter to **Model Surgery**, select an expanded or
healed checkpoint, and choose **Use for training**. The model library supports
search by name or run ID and sorting by date or name. See the
[Model Surgery guide](docs/MODEL_SURGERY.md) for the full workflow.

A local Phi-3 verification expanded a 3.836B checkpoint to 3.937B and passed its
initial output check. The estimated expansion RAM fell from 24.47 GiB to
5.43 GiB. Smart resource planning for expansion and full-model training on
supported workstations ships in this release.

### Models and storage

On supported Windows setups, one local workspace shows CUDA and ROCm jobs,
trained artifacts, and completed studio runs. Use **Models** to review local
storage and related datasets before permanent deletion. See the
[Models and storage guide](docs/wiki/Models-and-Storage.md).

Use **Test & Compare** to review training examples, compare the trained model
with the original checkpoint and additional benchmarks, and download the portable
evaluation page. See [Model testing and comparison](docs/wiki/Model-Testing-and-Comparison.md).

Approved installers receive the runtime through controlled package systems:

* Docker/OCI images: `ghcr.io/ddkits/ai-model-builder-backend:1.4.31` and `ghcr.io/ddkits/ai-model-builder-frontend:1.4.31`
* npm/GitHub Packages: `@ddkits/ai-model-builder-core-private@1.4.31`

See [Core Access](docs/CORE_DISTRIBUTION_GITHUB.md) for authentication and
troubleshooting.

## Governance And The Reallexi Ethics Rules Group

Every trained text and code model is governed, and nothing ships unapproved:

* **Reallexi Ethics rules group.** Each model trains under it, and it overrides
  every other rule the model carries. Model owners cannot remove the mandatory
  rules; optional rules can be removed per training job.
* **Inspection of the base model's own rules.** Chat-template system prompts,
  model-card ethics sections, use policies, licenses and token filters are
  listed with file and line, and each one can be kept or removed.
* **Governance workspace.** Each policy and each model is approved with an
  audit trail. Publishing, download, export and prompt API serving stay
  blocked until both approvals stand. A verified local admin can add and edit
  rules and approve or suspend extensions.
* **Owner control.** The installation owner decides which rules are locked
  with `REALLEXI_ETHICS_LOCKED_RULES` in `.env`.

See the [Governance overview](https://llm.reallexi.io/#governance).

## Automatic Phased Training

Large targets can be divided into bounded, non-overlapping windows. Each
successful phase saves checkpoint evidence and a usable adapter or full model,
then starts the next configured window automatically. The UI groups internal
phase history as one logical model chain and reports progress across the total
sample target.

If the current phase is interrupted, **Continue Phase** resumes that same
window from its latest safe state. Automatic training stops at the configured
target and never extends it silently. See the detailed
[Phased Training guide](docs/PHASED_TRAINING.md).

## Hugging Face Account Workspace

The local application centralizes Hugging Face models, datasets, Spaces, and
organization namespaces in one responsive workspace. Maintainers can create and
configure repositories, control Space lifecycle and hardware, manage public
variables and write-only secrets, and use exact confirmation for permanent
deletion. Remote controls require both local admin authorization and the Hub
account's own permissions. See the public-safe
[Hugging Face workspace guide](docs/HUGGINGFACE_WORKSPACE.md).

## Why Contribute

The public repository is designed for useful work that does not require private
application source. Community contributions can improve:

* setup, troubleshooting, and model-building documentation;
* accessibility, responsive guidance, and translations;
* public dataset metadata, license review, and provenance notes;
* reproducible test and evaluation scenarios;
* extension, theme, source-catalog, and template proposals; and
* issue triage and safe synthetic examples.

Start with [CONTRIBUTING.md](CONTRIBUTING.md), keep every example public-safe,
and explain user impact plus validation evidence.

## Support The Ecosystem

Community funding supports compatibility work, documentation, validation,
accessibility, and contribution review:

* [GitHub Sponsors](https://github.com/sponsors/ddkits)
* [Buy Me a Coffee](https://buymeacoffee.com/ddkits)
* [Reallexi sponsorship](https://reallexi.io/sponsor)

Sponsorship does not transfer ownership, maintainer access, voting rights, or
release authority. See [Sponsorship](docs/SPONSORSHIP.md) for the public policy.

## Documentation

* [Documentation index](docs/README.md)
* [Contributing](CONTRIBUTING.md)
* [Public repository rules](docs/PUBLIC_REPOSITORY_GUIDE.md)
* [Extensions and themes](docs/EXTENSIONS.md)
* [Feature and extension access](docs/FEATURE_ACCESS_GUIDE.md)
* [Training source proposals](docs/TRAINING_DATA_SOURCES.md)
* [Model artifacts and downloads](docs/MODEL_ARTIFACTS.md)
* [Hugging Face account workspace](docs/HUGGINGFACE_WORKSPACE.md)
* [Phased and incremental training](docs/PHASED_TRAINING.md)
* [Model Surgery](docs/MODEL_SURGERY.md) and [wiki](docs/wiki/Model-Surgery.md)
* [Personal and commercial policy](docs/PERSONAL_COMMERCIAL_POLICY.md)
* [Sponsorship](docs/SPONSORSHIP.md)

## Repository Boundary

This repository intentionally contains public guides, community templates,
launcher validation, and versioned runtime references only. It does not contain
application implementation, internal operations, customer data, credentials,
model artifacts, or the source for the guidelines website.

GitHub Pages must remain disabled for this repository. The public-facing
guidelines at https://llm.reallexi.io are built and deployed by Reallexi LLC
from a separately controlled source repository.

## Services

* UI: http://localhost:55173
* API: http://localhost:58080

All app ports stay in the required `54376-64322` range.
