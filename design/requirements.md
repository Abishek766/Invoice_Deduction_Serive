# Project Requirement: Invoice Deduction Service

## 1. Client Business Background

A mid-size company receives hundreds of vendor invoices every month through email, primarily in PDF format. The Accounts Payable (AP) team currently processes these invoices manually.

The AP team needs to:
- Extract information from vendor invoices.
- Identify the vendor and corresponding Purchase Order (PO).
- Verify invoice amounts, tax details, and purchased items against the PO.
- Identify missing or inconsistent information.
- Decide whether an invoice can be approved, rejected, or requires human review.

The company wants to automate this process using AI-based document extraction, identification, and validation.

### Business Challenges

Invoices received from vendors have different formats and structures:

- Machine-readable PDFs and scanned PDFs.
- Itemized or bundled line items.
- Tax included in the total or mentioned separately.
- PO references explicitly mentioned or implied.
- Missing invoice fields or incomplete information.
- Duplicate invoices.
- Multiple invoices associated with one PO.
- Differences between invoice and PO amounts.

The solution must support these variations and provide a reasoned processing outcome.

---

## 2. Overall System Architecture

The application consists of two independent backend services.

### Service 1: Invoice Processing Service

This service exposes two APIs:

1. `POST /processing_invoice`
2. `GET /get_processing_invoice`

Its responsibilities include:
- Accepting invoice processing requests.
- Validating API request data and checking document duplicates.
- Preprocessing the uploaded document.
- Extracting invoice information using LlamaParse.
- Identifying missing or incomplete invoice fields.
- Calling the Deduction Service when additional identification or deduction is required.
- Performing the final approval and validation workflow.
- Maintaining request status and processing history.
- Sending live processing updates to the frontend using Server-Sent Events (SSE).

### Service 2: Deduction Service

This service exposes:

1. `POST /Deduction`

Its primary responsibility is to identify missing invoice information by selecting and executing the appropriate detection tools dynamically.

The Deduction Service must be independently deployable and maintainable.

---

## 3. Scope of the Deduction Service

The Deduction Service receives extracted invoice information from the Invoice Processing Service.

It must identify which information is missing, select the appropriate tools, execute the required detection workflows, and return the identified information with confidence scores and validation results.

### 3.1 Detection Workflows

The service must support the following four detection workflows.

#### A. Vendor Identification

**Objective:** Identify the vendor associated with the invoice.

Requirements:
- Check whether vendor information is already available.
- If a PO number is available, retrieve the vendor associated with that PO.
- If the PO number is unavailable, use available invoice information such as vendor name, email, or contact details to identify the vendor.
- Verify the identified vendor against the allowed vendor list.
- Return the identified vendor details and confidence score.

#### B. PO Identification

**Objective:** Identify the purchase order associated with the invoice.

Requirements:
- Identify the vendor before attempting PO matching when vendor information is unavailable.
- Retrieve relevant PO records associated with the identified vendor.
- Consider available information such as PO date, status, item descriptions, quantities, and amounts.
- Use semantic similarity to identify relevant PO candidates based on invoice and PO item descriptions.
- Use an LLM to select the most relevant PO from the candidate records.
- Return the selected PO details and confidence score.

#### C. Tax Deduction

**Objective:** Identify and validate the tax information associated with the invoice.

Requirements:
- Extract available tax information from the invoice and associated PO.
- Identify the applicable tax amount and percentage where available.
- Calculate or validate the tax amount using available invoice and PO information.
- Compare the invoice tax amount with the expected tax amount.
- Return the calculated values, variance, and validation result.

The service must not assume a fixed tax jurisdiction. Tax validation must use the information and applicable configuration available for the invoice.

#### D. Total Amount Deduction

**Objective:** Identify and validate the invoice's total amount.

Requirements:
- Extract the item costs and relevant amount details.
- Calculate the expected invoice total using the available information.
- Compare the invoice total against the corresponding PO amount.
- Apply the configured amount tolerance.
- Return the calculated total, invoice total, variance, and validation result.

---

## 4. Dynamic Tool Selection and Execution

The service must use an LLM-based dynamic tool-selection approach.

The service must not execute all four workflows for every invoice.

Instead, the LLM should:
1. Receive the extracted invoice information and missing-field details.
2. Identify which required information is unavailable.
3. Select the relevant detection tools.
4. Determine the correct execution order based on dependencies.
5. Execute the selected tools.
6. Use the outputs of completed tools as inputs for subsequent tools when required.
7. Return the final identification and deduction results.

### Example Scenarios

**Scenario 1: Both vendor and PO are missing**

- Execute Vendor Identification first.
- Use the identified vendor to retrieve relevant PO candidates.
- Execute PO Identification.
- Execute Tax Deduction and Total Amount Deduction if their required information is unavailable.

**Scenario 2: Vendor is available, but PO is missing**

- Skip Vendor Identification.
- Execute PO Identification.
- Execute other required deduction workflows based on missing information.

**Scenario 3: Vendor and PO are already available**

- Skip both identification workflows.
- Execute only the required tax or total amount deduction workflows.

The LLM must follow the tool instructions and dependency requirements while selecting the appropriate execution sequence.

---

## 5. Threshold Configuration

All thresholds must be configurable through a JSON configuration file. Avoid hardcoding threshold values inside the detection logic.

### 5.1 Allowed Vendor List

Initially, use the following vendor list:

- ABC Technologies Pvt Ltd
- Global Office Supplies
- Smart Electronics Pvt Ltd
- Prime IT Solutions
- XYZ Traders

### 5.2 Identification Confidence Thresholds

Apply these thresholds to Invoice Identification and PO Identification.

| Decision | Threshold |
|---|---:|
| Accepted | 0.85 |
| Rejected | 0.65 |
| Human review | Between 0.65 and 0.85 |

### 5.3 Tax Amount Variance Thresholds

| Decision | Threshold |
|---|---:|
| Accepted | 0.01 |
| Rejected | 0.03 |
| Human review | Between 0.01 and 0.03 |

### 5.4 Total Amount Variance Thresholds

| Decision | Threshold |
|---|---:|
| Accepted | 0.01 |
| Rejected | 0.03 |
| Human review | Between 0.01 and 0.03 |

For identification scores:
- Score >= accepted threshold: Accept.
- Score < rejected threshold: Reject.
- Otherwise: Human review.

For amount and tax variance:
- Variance <= accepted threshold: Accept.
- Variance > rejected threshold: Reject.
- Otherwise: Human review.

Variance values must be represented as decimal percentages (for example, 0.01 represents 1%).

---

## 6. Deduction API Contract

### Endpoint

`POST /Deduction`

### Responsibility

Accept the invoice extraction results and missing-field information from the Invoice Processing Service, execute the required detection workflows, and return the results.

### Expected Request Information

The request should contain:

- `request_id`: Unique processing request identifier.
- `extracted_data`: Structured invoice information extracted by LlamaParse.
- `missing_fields`: List of fields that require additional identification or deduction.
- `available_context`: Relevant information already identified, such as vendor or PO details, if available.

The request schema should be validated using Pydantic.

### Expected Response Information

The response should contain:

- `request_id`
- `status`
- `identified_vendor`
- `identified_po`
- `tax_details`
- `total_amount_details`
- `confidence_scores`
- `validation_results`
- `remarks`

Only applicable detection results need to be populated. The service should not fabricate values for fields that could not be identified.

The response should clearly indicate whether the detection process completed successfully, requires human review, or failed.

---

## 7. Integration with the Invoice Processing Service

The Invoice Processing Service is the primary orchestrator of the overall invoice workflow.

The integration must follow this sequence:

1. The frontend submits an invoice to `POST /processing_invoice`.
2. The Invoice Processing Service validates the request and document.
3. The document is preprocessed and passed to LlamaParse.
4. Extracted invoice information is checked for missing or incomplete fields.
5. If additional identification or deduction is required, the Invoice Processing Service calls `POST /Deduction`.
6. The Deduction Service dynamically selects and executes the required tools.
7. The Deduction Service returns the identification and deduction results.
8. The Invoice Processing Service uses these results in its subsequent approval and validation workflow.
9. The Invoice Processing Service updates the processing status and returns the final outcome.

If no additional deduction is required, the Invoice Processing Service should continue without calling the Deduction Service.

### Live Processing Updates

The frontend connects only to the Invoice Processing Service through SSE.

The Deduction Service must provide progress updates for its internal workflows to the Invoice Processing Service while execution is in progress.

Example events:

- Vendor Identification started.
- Vendor identified successfully.
- PO Identification started.
- PO identified successfully.
- Tax Deduction completed.
- Total Amount Deduction completed.

The Invoice Processing Service forwards these events to the frontend through its existing SSE connection.

The frontend should be able to display the individual detection stages and their statuses.

---

## 8. Database and Data Management

The Deduction Service must use the shared business data required for identification and validation.

Relevant existing tables:

- `vendors`
- `purchase_orders`
- `purchase_order_items`

The service must retrieve vendor and PO information from these tables rather than maintaining duplicate business records.

The overall application also maintains:

- `invoices`
- `invoice_items`
- `requests`
- `reviews`
- `error_logs`
- `llm_logs`

The Deduction Service should use `request_id` for request correlation and logging.

LLM logs should capture:
- Model name.
- Processing stage.
- Input token count.
- Output token count.
- Processing time.
- Request ID.

Error logs should capture:
- Request ID.
- Processing stage.
- Error type.
- Error message.
- Timestamp.

---

## 9. Error Handling

The Deduction Service must handle:

- Invalid API requests.
- Missing or insufficient invoice information.
- Vendor not found in the allowed vendor list.
- No matching PO found.
- Multiple ambiguous PO candidates.
- LLM execution failures.
- Tool execution failures.
- Database connectivity issues.
- Processing timeouts.

Errors must be logged with the corresponding request ID and processing stage.

The service must return meaningful error messages and appropriate HTTP status codes.

A low-confidence identification result or a business validation rejection should be represented as a business outcome, not automatically treated as an internal server error.

---

## 10. Technical Expectations

- Python backend.
- FastAPI for API development.
- Pydantic for request and response validation.
- LLM-based agent with dynamic tool selection.
- Modular implementation of the four detection workflows.
- Database integration for vendor and PO retrieval.
- Configurable JSON thresholds.
- Structured logging for errors and LLM usage.
- Independent deployment of the Deduction Service.
- API documentation through Swagger/OpenAPI.

---

## 11. Expected Deliverables

The first implementation should include:

1. A runnable FastAPI Deduction Service.
2. `POST /Deduction` endpoint.
3. Pydantic request and response schemas.
4. LLM agent with dynamic tool selection.
5. Four modular detection workflows:
   - Vendor Identification.
   - PO Identification.
   - Tax Deduction.
   - Total Amount Deduction.
6. Vendor and PO database integration.
7. Configurable threshold JSON.
8. Error handling and logging.
9. Progress event integration with the Invoice Processing Service.
10. Swagger documentation and sample API requests/responses.

**Implementation priority:** Build and test the Deduction Service independently first. Keep the API contract compatible with the Invoice Processing Service so both services can be integrated later.