# Ridgeline Quote Desk

## Repository

- GitHub: https://github.com/ferjozsot23/ridgeline-fs

## How to Run

- Python 3.11+. Install dependencies:
  ```bash
  python -m venv .venv && source .venv/bin/activate
  pip install -r requirements.txt
  ```
- Copy `.env.example` to `.env` and set `AWS_PROFILE`, `AWS_REGION=us-east-1`, `BEDROCK_MODEL_ID=qwen.qwen3-32b-v1:0`. The AWS profile needs Bedrock access to that model.
- Run the pipeline on every file in `rfqs/`. It writes one JSON file per RFQ to `outputs/` and prints a summary per RFQ:
  ```bash
  python run_pipeline.py            # uses the extraction cache in .cache/extractions/
  python run_pipeline.py --refresh  # ignores the cache and calls the model again
  ```
- Score the outputs against `answer_key/`. This writes `evaluation/results.json`:
  ```bash
  python evaluation/evaluate.py
  ```
- Debug a single step:
  ```bash
  python -m quote_desk.extract rfqs/rfq_01_email.txt
  ```

## Approach

### Pipeline

- `loaders.py` turns each file into plain text: `.txt` as is, `.pdf` with pdfplumber, `.xlsx` with openpyxl (one row per line, cells joined with `|`). Images are stubbed for now.
- `extract.py` has the LLM extract the customer and the line items.
- `match.py` maps each line to a Ridgeline part number, with a confidence score and flags.
- `run_pipeline.py` converts units, sets `needs_review`, and writes `outputs/<rfq_id>.json` (schema in `schema.py`).

### Extraction

- The model is Qwen3 32B (`qwen.qwen3-32b-v1:0`) on Amazon Bedrock in `us-east-1`, called through the Converse API with `temperature=0`.
- The output is structured through forced tool use (`record_rfq`, with a JSON schema) instead of free-text JSON. This removes code-fence and parsing problems.
- The LLM only reads and structures the RFQ. It never picks a Ridgeline product, and it doesn't resolve customers or units. Those steps are done in code, where they are deterministic and testable.
- Prompt rules cover the tricky cases:
  - **Quantities:** a vague amount ("a few") is `null`, and a spec number (HP, voltage, thread) is never the quantity.
  - **References between lines:** "same as above but 1/2\"" is resolved against the referenced line.
  - **Forwarded chains:** the most recent message wins, and the change is explained in `note`.
  - **Non-item rows:** delivery notes go to `non_item_rows`.
- The model's output is checked in code:
  - A unit is kept only if it appears right after a quantity in the line's verbatim `source_text`. This stops the model from assuming "ea" or reading "(we usually get boxes)" as the unit.
  - The customer is fuzzy-matched against `customers.csv`.
- Responses are cached on disk, keyed by model, prompt version, schema and input text. Re-runs cost nothing and are reproducible. Bumping `PROMPT_VERSION` invalidates the cache.

### Matching

Three tiers, tried in order:

1. **Ridgeline part number:** `RL` + 6 digits found in the catalog. Confidence 1.0.
2. **Cross reference:** the customer's or supplier's part number is in `cross_reference.csv`. Confidence 0.95. A note on the row lowers the confidence and adds a flag: `pkg qty differs` → 0.85, `close sub` → 0.8, any other note → 0.75. Conflicting duplicate rows → `null` + `xref_conflict`.
3. **Fuzzy description:** rapidfuzz `token_set_ratio` on normalized text (abbreviations, `2"` → `2 in`, `150#` → `150 lb`, bolt → hex cap screw). The rules:
   - A candidate must contain every spec token with digits from the request (sizes, threads, grades).
   - The best candidate must score at least 0.85 and beat the runner-up by at least 0.05.
   - Confidence is capped at 0.9, because a fuzzy match is never as certain as a part number. When the unit only breaks a tie, confidence is 0.75.

Rules applied to every tier:

- **Discontinued parts:** the pipeline follows `replaced_by` and adds the `discontinued_replaced` flag (confidence 0.85).
- **Previous orders:** "same as last order" is never guessed. The line gets `null` + `refers_to_previous_order`.
- **Units:** the request's unit is converted to the catalog unit. Examples:
  - A `PAIL` request matches a product sold `EA` as one 5 gal pail.
  - "300 bolts" against a product sold by the box of 100 gets `unit_unclear`.

### Key decisions

- **`null` with a flag instead of a close guess.** When nothing is clearly right, the part number stays `null`, gets `no_match` or `ambiguous_match`, and the closest candidate goes in `note`. A wrong part number on a quote costs more than a line that a person has to finish.
- **Review is decided line by line.** `needs_review` is true when confidence is under 0.8 or the line has any flag. Clean lines don't wait for the flagged ones.
- **Failures never stop the batch.** An unsupported format, a model error or an empty extraction becomes a single review line (`unsupported_format`, `extraction_failed`, `no_lines_extracted`) with the reason in `note`.
- **The answer key is used only by `evaluation/evaluate.py`.** The pipeline never reads it.

## Evaluation

- Scored on the RFQs that have an answer key: `rfq_01`, `rfq_02` and `rfq_03`, 19 lines in total. Lines are compared by line number, and a missing line counts as wrong.

### Metrics (`evaluation/evaluate.py`)

| Metric | How it is computed | Result at 0.8 |
|---|---|---|
| `extraction_accuracy` | Lines where quantity **and** unit both equal the answer key / all lines | **1.00** (19/19) |
| `match_precision` | Correct proposed parts / parts proposed (non-null part with confidence ≥ threshold) | **1.00** |
| `match_recall` | Correct proposed parts / lines whose answer has a part | **0.94** (16/17) |
| `auto_accept_accuracy` | Auto-accepted lines (no flags, confidence ≥ threshold) where part, quantity and unit are all right / auto-accepted lines | **1.00** (15/15) |
| `review_rate` | Lines that aren't auto-accepted / all lines | **0.21** (4/19) |
| Unmatchable lines | Lines whose answer is `null` and that we left `null` | **2/2** |

### Threshold: 0.8

Sweep from `evaluation/results.json`:

| Threshold | Precision | Recall | Auto-accepted (correct) | Review rate |
|---|---|---|---|---|
| 0.50–0.75 | 1.00 | 1.00 | 15 (15) | 21% |
| **0.80 (used)** | **1.00** | **0.94** | **15 (15)** | **21%** |
| 0.85 | 1.00 | 0.94 | 15 (15) | 21% |
| 0.90 | 1.00 | 0.88 | 15 (15) | 21% |
| 0.95 | 1.00 | 0.59 | 10 (10) | 47% |

- Precision is 1.00 at every threshold: the matcher never proposes a wrong part.
- From 0.50 to 0.90, the auto-accepted set doesn't change. Lines with weak evidence already carry a flag and go to review whatever the threshold.
- 0.95 is too strict. Five correct fuzzy matches (confidence 0.9) drop into review: the review rate goes from 21% to 47% and accuracy doesn't improve.
- 0.8 sits right above the weak-evidence confidences (0.75: unit tie-break or a cross-reference note) and below the solid ones (0.85–1.0). A weak match therefore goes to review even if a future change forgets to flag it.
- The recall loss at 0.8 is one correct line (`rfq_03` line 5, a cross-reference with a note, confidence 0.75). It still shows its part number; it just needs a person to confirm it.
- Caveat: 19 lines are too few for the sweep to separate thresholds between 0.50 and 0.90. The threshold follows from how the confidence tiers are designed, and it should be re-checked once the eval set grows.

### Growing the eval set

- Every RFQ a specialist reviews becomes a labeled case: the original file plus the corrected lines, in the `answer_key/` format.
- Add hard cases on purpose:
  - forwarded chains
  - "same as above" lines
  - vague quantities
  - discontinued parts
  - unit conversions
  - new file formats
  - photos, once OCR exists
- Track the score per tier (`match_method`) and per flag, so a regression in one tier isn't hidden by the overall number.
- Run `evaluate.py` before any change to the prompt, the thresholds or the cross reference. Block the change if precision or auto-accept accuracy drops.

## Production

```mermaid
flowchart TD
    %% Intake
    A[Inbound RFQ<br/>email / attachment / photo] --> B[Intake service<br/>store raw message + rfq_id]
    B --> C{Content type}
    C -->|Email body / text| D[Normalize to text<br/>strip signatures, quoted chain]
    C -->|PDF / DOCX / XLSX| E[Document parser]
    C -->|Photo / scan| F[OCR / vision model]
    C -->|Unknown format<br/>.docx, .msg, ...| FX[unsupported_format]
    E --> D
    F --> D

    %% Extraction
    D --> D2{Any text?}
    D2 -->|Empty / scanned PDF<br/>with no text layer| FE[extraction_failed]
    D2 -->|Yes| G[LLM extraction<br/>extract.py: customer + lines<br/>versioned prompt, JSON schema]
    G --> G2{Valid result?}
    G2 -->|Model error / timeout /<br/>no tool call, after retries| FE
    G2 -->|Zero line items| FN[no_lines_extracted]
    G2 -->|OK| H[Customer lookup<br/>customers.py]
    FX --> M
    FE --> M
    FN --> M

    %% Matching
    H --> I[Matching<br/>match.py]
    I --> I1[1. Ridgeline PN<br/>direct catalog hit]
    I --> I2[2. Cross reference<br/>cross_reference.csv]
    I --> I3[3. Fuzzy description<br/>rapidfuzz]
    I1 --> J[Discontinued?<br/>follow replaced_by + flag]
    I2 --> J
    I3 --> J
    J --> K[Unit conversion<br/>units.py]

    %% Confidence gate
    K --> L{Confidence check<br/>conf >= 0.8 and no flags?}
    L -->|Yes| N[Auto-approved draft quote]
    L -->|No| M[Human review queue<br/>line, flags, closest candidate, note<br/>or whole RFQ + original file]

    %% Review
    M --> R[Specialist review<br/>correct PN / qty / unit]
    R --> S{Approve?}
    S -->|Approve| N
    S -->|Reject / ask customer| T[Clarification email<br/>to customer]
    T --> A

    %% ERP
    N --> U[ERP<br/>add prices, stock, lead times]
    U --> V[Quote sent to customer]

    %% Feedback loop
    R -.->|Corrections /<br/>manually entered lines| W[(Corrections log)]
    W -.->|Failed or new-format RFQs<br/>+ the lines a person entered| Y
    W -.->|New customer / supplier PN mappings| X[(cross_reference.csv)]
    W -.->|Labeled RFQ + expected lines| Y[(Eval set<br/>answer_key)]
    X -.-> I2
    Y -.-> Z[Offline eval<br/>run before prompt / matcher changes]
    Z -.->|Gate deploy of new<br/>PROMPT_VERSION / thresholds| G

    %% Monitoring
    subgraph MON[Monitoring]
        M1[Pipeline metrics<br/>latency, errors, LLM cost, retries]
        M2[Quality metrics<br/>review rate, flag mix,<br/>match method mix, override rate]
        M3[Drift alerts<br/>review rate spike, new unmatched<br/>descriptions, eval score drop]
        M4[Failure tracking<br/>extraction_failed rate,<br/>unsupported_format count by type]
    end
    G -.-> M1
    FX -.-> M4
    FE -.-> M4
    FN -.-> M4
    M4 -.->|Same new format keeps arriving| NB[Backlog: add a loader<br/>+ eval cases for it]
    M4 -.->|Failure rate spike| M3
    I -.-> M2
    L -.-> M2
    R -.-> M2
    Z -.-> M3
    M2 -.-> M3
    M3 -.->|Page on-call / open ticket| R

    classDef human fill:#fde68a,stroke:#b45309,color:#000
    classDef store fill:#dbeafe,stroke:#1d4ed8,color:#000
    classDef llm fill:#ede9fe,stroke:#6d28d9,color:#000
    class M,R,S human
    class W,X,Y store
    class G,F llm
    class FX,FE,FN fail
    classDef fail fill:#fecaca,stroke:#b91c1c,color:#000
```

### Intake and extraction

- Emails and attachments land in an intake queue with a stable `rfq_id`, and the raw message is stored for audit.
- Each type has its own loader: text, PDF, XLSX, and OCR or a vision model for photos. Unknown formats go to review as `unsupported_format` instead of failing.
- The LLM call is retried on throttling and timeouts. If it still fails, the RFQ goes to review as `extraction_failed`.

### Matching and the confidence gate

- Same three tiers as offline. Cross reference and catalog are loaded from the ERP or a database instead of CSV files.
- Lines with confidence ≥ 0.8 and no flags go straight to a draft quote. All others go to the review queue with their flags, the closest candidate and a note.

### Human review and ERP

- A specialist sees the original RFQ next to the proposed lines, then fixes the part, quantity or unit and approves.
- Rejected lines trigger a clarification email to the customer.
- Approved lines go to the ERP, which adds prices, stock and lead times before the quote is sent.

### Feedback loop

- Corrections that map a customer or supplier part number to a Ridgeline part become new cross-reference rows. Next time the line matches in tier 2 instead of the fuzzy tier.
- Reviewed RFQs are added to the eval set. New prompt versions and thresholds have to pass it before they ship.

### Monitoring

- **Pipeline:** latency, errors, retries, LLM tokens and cost per RFQ.
- **Quality:**
  - review rate
  - flag mix and match-method mix
  - override rate: how often specialists change a line that was auto-accepted, which is the real precision in production
- **Failures:** the `extraction_failed` rate, and `unsupported_format` counts by file type. A format that keeps arriving goes on the backlog for a new loader.
- **Alerts:** the review rate spikes, the override rate rises, or the eval score drops.
