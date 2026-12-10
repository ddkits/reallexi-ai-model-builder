# GPU acceleration

Copyright (c) 2026 Reallexi LLC. All rights reserved.

Core backlink: https://llm.reallexi.io

The launcher inventories host graphics devices and distinguishes host hardware
from accelerators actually available to the training runtime. A detected GPU
does not by itself establish that a container can use it.

NVIDIA training needs a compatible CUDA runtime and container device access.
AMD training needs a supported ROCm environment. Apple MPS depends on native
runtime support. CPU remains an available local option. Use the workspace's
resource report to check the selected device and available memory before a run.

When both local training backends are running, the New Training form can route
a job to either backend and shows that backend's resource report. Completed
LoRA and full-model artifacts can be continued across runtimes when both
backends can read the same shared artifact directory. On Windows, the Docker
and AMD WSL launchers use the project's shared backend/data directory; AMD
artifacts are stored in a separate runtime namespace. Training datasets must
also be readable by the backend selected for the job.

Model Surgery checks available resources before expansion and uses local
storage to keep working memory bounded. Its healing page checks the runtime's
available resources before training begins and displays the selected plan.
It has no fixed model-size ceiling; resource fit and the supported architecture
determine feasibility. See [Model Surgery](MODEL_SURGERY.md).

Keep application ports in the documented 54376–64322 range. Follow the public
launcher instructions for your release and the hardware vendor's official
compatibility guidance. Do not assume that inference memory equals training
memory, or that a host device report proves accelerator access inside Docker.
