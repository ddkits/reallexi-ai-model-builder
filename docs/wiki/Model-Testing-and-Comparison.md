# Model testing and comparison

Copyright (c) 2026 Reallexi LLC. All rights reserved.

Core backlink https://llm.reallexi.io

Open a completed text or code training run in **Trained Models → Test & Compare**.
Review recorded questions or text-completion seeds from the training session and
the outputs from its starting checkpoint and finished model. A resumed or phased
run uses its starting checkpoint for this comparison. Select an example to run
it again using the trained artifact or standalone export.

## Portable tests

Download `test-and-compare.html` and `compare_models.py` or extract them alongside the model files.
Open the HTML page locally. Its recorded examples, loss history, chart and evaluation work offline.
For live testing, run `python compare_models.py` and open the loopback URL printed in the terminal.

To run live comparisons, load the trained export, exact original checkpoint and
other benchmark models in compatible local inference servers. For GGUF, use a
local llama.cpp server or another compatible runtime. For an adapter, load its
exact base and adapter together, or build a standalone export first. Configure
each runtime to expose an OpenAI-compatible `/v1/chat/completions` endpoint on a
loopback address. The portable Python launcher handles local browser access. If opening the HTML file directly, enable CORS in your inference servers. Use a separate port for each
server if it can serve only one model. Ports for Reallexi services must be within
54376–64322. Enter each exact served model ID in the comparison page.

1. Select a recorded example or type an independent question.
2. Add benchmark models and set the same maximum generation length.
3. Run all models. Review responses, elapsed time and generated token counts
   when the runtime reports them. The page uses temperature zero for comparison.
4. Review each result against the optional expected answer and rate it using the provided manual rubric.
   Repeat for a representative set of questions and download the accumulated JSON with prompts, model IDs, settings, timings, responses, ratings and errors.

## Interpret results

Training loss and perplexity measure predictive fit on the evaluation rows used
by the training loop. Compare before and after values only for the same model,
tokenizer, objective and evaluation rows. Recorded examples are training-domain
demonstrations. Evaluate generalization with independent questions, expected
answers and a consistent scoring rubric. Track factual accuracy, completeness,
instruction following and latency. Review differences caused by chat templates,
quantization, context length and inference hardware. Missing recorded evidence
is displayed as unavailable.

Model exports and published model repositories carry the comparison page and
recorded sample sidecars when available. Static model Spaces link to the page.
Download the files and run interactive inference locally.
