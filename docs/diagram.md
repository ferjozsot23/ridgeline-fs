# Quote Desk: production flow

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

## Failures and new formats

An RFQ the pipeline can't read is never dropped and never stops the batch. It becomes a single review line with `needs_review: true`, one of the flags below, and the reason in `note`. The reviewer gets the original file and types in the lines (`review_output()` in `run_pipeline.py`).

| Flag | When |
|---|---|
| `unsupported_format` | No loader for the file type (e.g. `.docx`, `.msg`) |
| `extraction_failed` | No text in the file, or the model call raised (timeout, throttling, no tool call) |
| `no_lines_extracted` | The model ran but returned zero line items |
| `stub` | Known but not yet supported input (the photo RFQ) |

A new format first shows up as `unsupported_format` in failure tracking. Once it keeps arriving, it goes on the backlog: write a loader for it, and use the RFQs that reviewers typed in by hand as its first eval cases.

## Notes

- **Confidence gate**: same rule as `run_pipeline.py`. A line goes to review if confidence is below 0.8 or it has any flag (`no_match`, `ambiguous_match`, `discontinued_replaced`, `unit_unclear`, `quantity_missing`, `stub`, ...).
- **Line level, not RFQ level**: clean lines can move to the ERP while flagged lines wait in the queue. The quote goes out once every line is resolved.
- **Feedback loop**: a specialist correction that maps a customer or supplier part number to a Ridgeline PN becomes a new `cross_reference.csv` row, so the next RFQ matches it in tier 2 instead of fuzzy. Each reviewed RFQ is also added to the eval set.
- **Eval as a deploy gate**: changes to the extraction prompt (`PROMPT_VERSION`), the fuzzy thresholds or the unit rules are run against the eval set before release.
- **Monitoring**: watch the override rate (how often specialists change an auto-matched line). If it goes up while the review rate stays flat, the confidence scores are miscalibrated.
