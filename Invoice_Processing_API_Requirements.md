# Requirement Document – Invoice Processing API

## 1. Objective

The Invoice Processing API manages the complete invoice processing lifecycle, from receiving an invoice to extracting its information, initiating required deductions, performing final validations, and determining the processing outcome.

The API supports three processing flows through a single endpoint:

1. **Invoice Extraction** – Process a newly submitted invoice.
2. **Retry** – Reprocess an invoice whose previous processing failed.
3. **Review** – Continue processing based on a human review decision.

The API must maintain processing status, execution history, errors, and results so that the frontend can display the complete processing lifecycle.

## 2. API Scope

The Invoice Processing Service is responsible for:

- Validating incoming API requests.
- Validating invoice files and preventing duplicate document processing.
- Preprocessing invoice documents.
- Extracting invoice information using LlamaParse.
- Identifying missing or incomplete invoice fields.
- Invoking the Deduction Service when required.
- Performing final invoice validation.
- Determining the final processing outcome.
- Maintaining processing records and execution history.
- Providing processing status and results to the frontend.
- Streaming processing progress through Server-Sent Events (SSE).

The API must not independently implement business operations owned by the Deduction Service.

## 3. Supported Processing Flows

### 3.1 Invoice Extraction

**Objective:** Process a newly submitted invoice from the beginning.

**Requirements:**

1. Accept the invoice file and validate the request.
2. Validate the file format, file availability, and other required request parameters.
3. Generate a checksum for the uploaded document.
4. Check whether the same document has already been submitted or processed.
5. If the document is a duplicate, prevent duplicate processing and return the appropriate existing processing information.
6. If it is a new document, create a processing request and initialize its status.
7. Preprocess the invoice document to improve extraction quality.
8. Extract invoice information using LlamaParse.
9. Store the extracted invoice information.
10. Identify missing or incomplete invoice fields.
11. If deduction or identification is required, invoke the Deduction API with the extracted information and missing fields.
12. Receive the deduction results and processing decisions.
13. Perform final invoice validation using the extracted information and deduction results.
14. Determine the final outcome:
    - Approved
    - Rejected
    - Human Review
15. Persist the final processing result and update the processing status.
16. Stream the processing stages and their outcomes to the frontend through SSE.

**Expected outcome:** A newly submitted invoice is processed, validated, and assigned an appropriate final status.

### 3.2 Retry

**Objective:** Reprocess an invoice whose previous processing attempt failed due to a technical or processing error.

**Requirements:**

1. Accept the existing processing request identifier.
2. Retrieve the corresponding processing record.
3. Verify that the request is eligible for retry.
4. Identify the failed processing stage and the associated error.
5. Re-execute the required processing flow based on the failure.
6. Preserve the previous execution history instead of overwriting it.
7. Update the current processing attempt and its status.
8. Invoke the Deduction Service again if the retry requires deduction processing.
9. Perform the remaining validations after successful recovery.
10. Update the final processing outcome.
11. Stream retry progress and results through SSE.

**Important requirements:**

- Retry must not create an unrelated new invoice processing record.
- Previous execution history and error details must remain available.
- The retry flow must avoid applying the same financial updates more than once.
- A failed retry must also be recorded in the processing history.

**Expected outcome:** A previously failed invoice processing request is re-executed, and its status is updated based on the new attempt.

### 3.3 Review

**Objective:** Continue the invoice processing lifecycle based on a human review decision.

**Requirements:**

1. Accept the existing processing request identifier.
2. Accept the human review decision:
   - `approved`
   - `rejected`
3. When the decision is `rejected`, also accept the rejection details:
   - `reason`: the human-readable rejection reason (required).
   - `reason_id`: the identifier of the rejection reason (required).
4. Retrieve the corresponding processing record.
5. Verify that the invoice is eligible for human review.
6. Validate the submitted review decision. For a `rejected` decision, the request must be refused as a client error (HTTP 400) if `reason` or `reason_id` is missing, empty, or invalid.
7. Store the review decision and associated review information.
8. If the decision is `approved`, continue the applicable post-review processing and update the invoice outcome.
9. If the decision is `rejected`, follow the rejection handling defined in section 3.3.1.
10. Preserve the previous processing results and execution history.
11. Update the processing status.
12. Stream the review processing progress and result through SSE.

**Expected outcome:** The invoice processing lifecycle is updated based on the human review decision.

#### 3.3.1 Rejection Handling

When the human review decision is `rejected`, the system must:

1. **Update status:** Update the processing request status to `REJECTED`.
2. **Save review history:** Save the rejection decision in the review history as a new entry, without overwriting earlier history. The entry must contain:
   - Processing request ID
   - Decision (`rejected`)
   - Rejection `reason`
   - `reason_id`
   - Reviewer information, when available
   - Timestamp of the decision
3. **Return rejection response:** Return a rejection response containing the rejection `reason` and `reason_id`, in addition to the standard response fields (request identifier, status, stage, message).
4. **Expose to the frontend:** Make both `reason` and `reason_id` available to the frontend through:
   - The `POST /processing_invoice` review response.
   - The final SSE event of the review flow.
   - The `GET /get_processing_invoice` response, in both the current result and the review history.

**Important requirements:**

- A rejection through human review is a business outcome, not a technical failure. It must not set the status to `FAILED`.
- A rejected review must not trigger any post-review processing that applies to approved invoices.
- Submitting the same rejection again for an already rejected invoice must not create a conflicting outcome or duplicate processing effects.
- The reason and `reason_id` returned must be exactly those that were stored in the review history.

**Expected outcome:** A rejected invoice has status `REJECTED`, its rejection decision is recorded in the review history, and the frontend can display the rejection reason and `reason_id`.

## 4. Common Processing Requirements

These requirements apply across the relevant processing flows.

| Requirement | Description |
|---|---|
| Request validation | Validate required fields and request parameters. |
| File validation | Validate the uploaded invoice document. |
| Duplicate detection | Prevent duplicate document processing using checksum validation. |
| Extraction | Extract invoice information using LlamaParse. |
| Missing-field detection | Identify fields that require additional identification or deduction. |
| Deduction integration | Invoke the Deduction Service when required. |
| Final validation | Validate the invoice using available extracted and verified information. |
| Status management | Maintain the current processing status. |
| Execution history | Preserve processing attempts, stages, and outcomes. |
| Review history | Preserve every human review decision, including rejection reason and `reason_id`. |
| Error handling | Capture and record processing errors. |
| SSE | Stream processing progress and results to the frontend. |

## 5. Processing Status Requirements

The system must maintain an appropriate status for each processing request.

Suggested status lifecycle:

```text
PENDING
   |
   v
PROCESSING
   |
   +------> APPROVED
   |
   +------> REJECTED
   |
   +------> HUMAN_REVIEW
   |
   +------> FAILED
```

Status definitions:

- `PENDING`: Request received but processing has not started.
- `PROCESSING`: Processing is currently running.
- `APPROVED`: Invoice passed the required validations.
- `REJECTED`: Invoice was rejected, either by the processing decision or by a human reviewer. A human rejection carries a rejection reason and `reason_id`.
- `HUMAN_REVIEW`: Invoice requires human intervention.
- `FAILED`: Processing encountered a technical or execution failure.

A business rejection or human-review outcome must not automatically be treated as a technical failure.

A `HUMAN_REVIEW` invoice moves to `REJECTED` when a reviewer submits a `rejected` decision, and to `APPROVED` (after post-review processing) when a reviewer submits an `approved` decision.

## 6. Processing History and Logging

The system must maintain sufficient information to track every processing request.

It must record:

- Processing request ID.
- Processing flow type.
- Invoice document checksum.
- Current processing stage.
- Overall processing status.
- Extraction results.
- Deduction Service request and response information.
- Validation results.
- Human review decisions, when applicable, including for a `rejected` decision the rejection reason, `reason_id`, reviewer information (when available) and decision timestamp.
- Processing timestamps.
- Error details, when applicable.
- Previous retry attempts and their outcomes.

The system must preserve historical processing information when a retry or review occurs.

## 7. API Response Requirements

The API must provide:

- Processing request identifier.
- Current processing status.
- Current processing stage.
- Processing outcome, when available.
- Relevant error or review information.
- Rejection reason and `reason_id`, when the invoice was rejected through human review.
- Appropriate response messages.

The API must distinguish between successful processing, business-level outcomes, client errors, and internal technical failures.

| HTTP status | Purpose |
|---|---|
| 200 | Successful API execution |
| 210 | Business-level outcome requiring attention, such as human review or rejection (including a human-review rejection response) |
| 400 | Invalid request or client-side validation failure (including a `rejected` review submitted without a valid `reason` or `reason_id`) |
| 500 | Internal technical failure |

The processing API must also provide a separate status retrieval operation so the frontend can retrieve processing details and history.

## 8. API Operations in Scope

The Invoice Processing Service exposes these two operations:

| API | Responsibility |
|---|---|
| `POST /processing_invoice` | Handles invoice extraction, retry, and review flows. |
| `GET /get_processing_invoice` | Retrieves invoice processing status, results, and history, including review decisions with rejection reason and `reason_id`. |

The Deduction Service remains a separate service with its own API.

## 9. Important Design Constraints

1. All three flows must be handled through the same processing endpoint using the `source_type` parameter.
2. The supported `source_type` values are `invoice_extraction`, `retry`, and `review`.
3. The review flow must accept `review` as either `approved` or `rejected`.
4. A `rejected` review must include a rejection `reason` and `reason_id`.
5. The retry and review flows must reference an existing processing request.
6. The system must preserve processing history across retries and reviews.
7. The frontend must be able to track processing stages through SSE.
8. The system must distinguish business outcomes from technical failures.
9. Financial updates must be protected against duplicate application during retries.
10. The rejection reason and `reason_id` stored in review history must be the same values returned to the frontend.

## 10. Acceptance Criteria

- [ ] A new invoice can be submitted and processed.
- [ ] Invalid requests and unsupported files are rejected appropriately.
- [ ] Duplicate documents are detected.
- [ ] Invoice information is extracted and stored.
- [ ] Missing fields are identified correctly.
- [ ] Deduction Service is invoked when required.
- [ ] Final invoice validation produces the appropriate outcome.
- [ ] Failed processing requests can be retried.
- [ ] Human-review decisions can be submitted and processed.
- [ ] A `rejected` review without a valid `reason` or `reason_id` is refused with HTTP 400.
- [ ] A `rejected` review updates the processing status to `REJECTED`.
- [ ] A `rejected` review is saved in the review history with its reason and `reason_id`.
- [ ] A `rejected` review returns a response containing the rejection reason and `reason_id`.
- [ ] The rejection reason and `reason_id` are available to the frontend through the review response, the final SSE event, and the GET API.
- [ ] A human rejection is not recorded as a technical failure.
- [ ] Previous processing history is preserved.
- [ ] Duplicate financial updates are prevented.
- [ ] Processing stages and results are streamed through SSE.
- [ ] Processing status and history can be retrieved through the GET API.
