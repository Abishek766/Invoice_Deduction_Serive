from src.repository import log_repository
from src.repository.log_repository import new_error_id, new_log_id
from src.schemas.log_entry import ErrorLogEntry, LLMLogEntry, new_timestamp


def test_llm_log_round_trip_with_nullable_tokens(data_root):
    entry = LLMLogEntry(
        log_id=new_log_id(),
        request_id="REQ-1",
        processing_stage="tool_selection",
        model_name="stub",
        input_tokens=None,
        output_tokens=None,
        processing_time=0.1,
        created_at=new_timestamp(),
    )
    log_repository.append_llm_log(entry)
    rows = __import__("src.repository", fromlist=["read_json_array"]).read_json_array(
        "llm_logs.json"
    )
    assert len(rows) == 1
    assert rows[0]["request_id"] == "REQ-1"
    assert rows[0]["input_tokens"] is None


def test_error_log_creates_file_when_absent(tmp_path, monkeypatch):
    from src.config import settings as settings_module

    monkeypatch.setattr(settings_module, "DATA_DIR", tmp_path)
    entry = ErrorLogEntry(
        error_id=new_error_id(),
        request_id="REQ-2",
        processing_stage="vendor_identification",
        error_type="ToolExecutionError",
        error_message="boom",
        created_at=new_timestamp(),
    )
    log_repository.append_error_log(entry)
    rows = __import__("src.repository", fromlist=["read_json_array"]).read_json_array(
        "error_logs.json"
    )
    assert len(rows) == 1
    assert rows[0]["error_type"] == "ToolExecutionError"
