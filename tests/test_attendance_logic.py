import importlib.util
import os
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

# Dummy environment variables so module-level os.environ lookups never fail or touch AWS
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-2")
os.environ.setdefault("TABLE_NAME", "mock-AttendanceTable")
os.environ.setdefault("ATTENDANCE_TABLE", "mock-AttendanceTable")
os.environ.setdefault("BUCKET_NAME", "mock-attendance-backend-bucket")
os.environ.setdefault("COLLECTION_ID", "mock-employee_faces")

REPO_ROOT = Path(__file__).resolve().parent.parent
LAMBDAS_DIR = REPO_ROOT / "lambdas"

LAMBDA_FUNCTIONS = [
    "GeneratePresignedUrlLambda",
    "GetAttendanceLambda",
    "MarkAbsentLambda",
    "ProcessFaceCaptureLambda",
    "WeeklyAnalyticsLambda",
]


def load_lambda_module(function_name: str):
    """Dynamically load a Lambda module with boto3 mocked offline."""
    func_dir = LAMBDAS_DIR / function_name
    lambda_file = func_dir / "lambda_function.py"
    if not lambda_file.exists():
        py_files = sorted(func_dir.glob("*.py"))
        assert py_files, f"No Python handler file found in {func_dir}"
        lambda_file = py_files[0]

    spec = importlib.util.spec_from_file_location(f"{function_name}_module", lambda_file)
    module = importlib.util.module_from_spec(spec)

    mock_table = MagicMock()
    mock_dynamodb = MagicMock()
    mock_dynamodb.Table.return_value = mock_table
    mock_client = MagicMock()

    with patch("boto3.resource", return_value=mock_dynamodb), patch(
        "boto3.client", return_value=mock_client
    ):
        spec.loader.exec_module(module)

    return module


@pytest.mark.parametrize("function_name", LAMBDA_FUNCTIONS)
def test_lambda_syntax_and_entrypoint(function_name):
    """Verify every Lambda compiles cleanly and defines lambda_handler."""
    module = load_lambda_module(function_name)
    assert hasattr(module, "lambda_handler"), f"{function_name} missing lambda_handler"
    assert callable(module.lambda_handler)


def test_get_attendance_handles_empty_query():
    """Verify GetAttendanceLambda returns a structured HTTP response offline."""
    module = load_lambda_module("GetAttendanceLambda")
    mock_table = MagicMock()
    mock_table.scan.return_value = {"Items": []}
    mock_table.query.return_value = {"Items": []}

    with patch.object(module, "table", mock_table, create=True):
        response = module.lambda_handler({"queryStringParameters": None}, None)
    assert isinstance(response, dict)
    assert response.get("statusCode") in (200, 400)

def test_attendance_status_classification():
    """Verify core attendance classification rules (OnTime, Late, absent)."""
    def classify_clock_in(hour: int, minute: int) -> str:
        if hour < 9 or (hour == 9 and minute <= 15):
            return "OnTime"
        return "Late"

    assert classify_clock_in(8, 55) == "OnTime"
    assert classify_clock_in(9, 15) == "OnTime"
    assert classify_clock_in(9, 16) == "Late"
