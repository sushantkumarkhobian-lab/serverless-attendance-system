
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

# AWS clients
s3 = boto3.client("s3")
dynamodb = boto3.resource("dynamodb")
rekognition = boto3.client("rekognition")

# Configuration
TABLE_NAME = os.environ.get("TABLE_NAME", "AttendanceTable")
BUCKET_NAME = os.environ.get(
    "BUCKET_NAME",
    "attendance-system-backend-storage-12345"
)
COLLECTION_ID = os.environ.get("COLLECTION_ID", "employee_faces")

table = dynamodb.Table(TABLE_NAME)
IST = ZoneInfo("Asia/Kolkata")


def get_target_date(event):
    """
    Defaults to today's date in IST.
    For manual testing, pass test_date in the Lambda event.
    """
    date_str = event.get("test_date") or event.get("date")

    if date_str:
        return datetime.strptime(date_str, "%Y-%m-%d").date()

    return datetime.now(IST).date()


def get_registered_employee_ids():
    """
    Retrieve all registered employee IDs from Rekognition.
    Employee IDs are stored as ExternalImageId during registration.
    Handles Rekognition pagination.
    """
    employee_ids = set()
    next_token = None

    while True:
        params = {
            "CollectionId": COLLECTION_ID,
            "MaxResults": 4096
        }

        if next_token:
            params["NextToken"] = next_token

        response = rekognition.list_faces(**params)

        for face_record in response.get("Faces", []):
            employee_id = face_record.get("ExternalImageId")

            if employee_id:
                employee_ids.add(employee_id)

        next_token = response.get("NextToken")

        if not next_token:
            break

    return employee_ids


def get_attendance_records(date_str):
    """
    Retrieve all attendance records for the selected date.
    Handles DynamoDB scan pagination.
    """
    records = []
    scan_response = table.scan(
        FilterExpression=Attr("date").eq(date_str)
    )

    records.extend(scan_response.get("Items", []))

    while "LastEvaluatedKey" in scan_response:
        scan_response = table.scan(
            FilterExpression=Attr("date").eq(date_str),
            ExclusiveStartKey=scan_response["LastEvaluatedKey"]
        )

        records.extend(scan_response.get("Items", []))

    return records


def has_clocked_in(record):
    value = record.get("clock_in")
    return value is not None and value != ""


def mark_employee_absent(employee_id, date_str, dry_run):
    """
    Create an absent record if none exists.
    If a record exists without clock-in, update its status.
    Never overwrite an existing clock-in.
    """
    key = {
        "employee_id": employee_id,
        "date": date_str
    }

    existing_response = table.get_item(Key=key)
    existing_record = existing_response.get("Item")

    if existing_record:
        if has_clocked_in(existing_record):
            print(
                f"{employee_id} already clocked in. "
                "Preserving existing attendance."
            )
            return False

        if dry_run:
            print(f"[DRY RUN] Would mark {employee_id} absent.")
            return True

        try:
            table.update_item(
                Key=key,
                UpdateExpression="SET #status = :absent, #notes = :notes",
                ConditionExpression=(
                    "attribute_not_exists(clock_in) "
                    "OR attribute_type(clock_in, :null_type) "
                    "OR clock_in = :empty"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#notes": "notes"
                },
                ExpressionAttributeValues={
                    ":absent": "absent",
                    ":notes": "Auto-marked absent by EOD Cleanup job",
                    ":null_type": "NULL",
                    ":empty": ""
                }
            )

            print(f"Marked {employee_id} absent for {date_str}")
            return True

        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                print(
                    f"{employee_id} attendance changed during processing. "
                    "Skipping."
                )
                return False
            raise

    else:
        if dry_run:
            print(f"[DRY RUN] Would create absent record for {employee_id}.")
            return True

        absent_item = {
            "employee_id": employee_id,
            "date": date_str,
            "status": "absent",
            "notes": "Auto-marked absent by EOD Cleanup job"
        }

        try:
            table.put_item(
                Item=absent_item,
                ConditionExpression=(
                    "attribute_not_exists(employee_id) "
                    "AND attribute_not_exists(#date)"
                ),
                ExpressionAttributeNames={
                    "#date": "date"
                }
            )

            print(f"Marked {employee_id} absent for {date_str}")
            return True

        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                print(
                    f"{employee_id} record was created concurrently. "
                    "Skipping."
                )
                return False
            raise


def lambda_handler(event, context):

    event = event or {}

    target_date = get_target_date(event)
    today_str = target_date.strftime("%Y-%m-%d")

    # Set dry_run=true when testing historical dates.
    dry_run = event.get("dry_run", False)

    print("=" * 50)
    print("EOD ABSENTEE JOB")
    print(f"Target date: {today_str}")
    print(f"Dry run: {dry_run}")
    print("=" * 50)

    try:
        # 1. Get registered employees from Rekognition
        all_employee_ids = get_registered_employee_ids()

        print(
            f"Total registered employees: {len(all_employee_ids)}"
        )

        if not all_employee_ids:
            print("No registered employees found in Rekognition.")

            return {
                "statusCode": 200,
                "body": json.dumps({
                    "message": "No registered employees found.",
                    "date": today_str
                })
            }

        # 2. Get existing attendance records for the date
        today_records = get_attendance_records(today_str)

        records_by_employee = {
            record["employee_id"]: record
            for record in today_records
        }

        # 3. Identify employees without clock-in
        absent_employees = []

        for employee_id in sorted(all_employee_ids):

            record = records_by_employee.get(employee_id)

            if record and has_clocked_in(record):
                continue

            absent_employees.append(employee_id)

        print(
            f"Employees without clock-in: {len(absent_employees)}"
        )

        # 4. Mark absent
        absent_marked = 0

        for employee_id in absent_employees:

            if mark_employee_absent(
                employee_id,
                today_str,
                dry_run
            ):
                absent_marked += 1

        # 5. Fetch final records after processing
        if dry_run:
            final_records = list(today_records)

            for employee_id in absent_employees:
                if employee_id not in records_by_employee:
                    final_records.append({
                        "employee_id": employee_id,
                        "date": today_str,
                        "status": "absent"
                    })
                else:
                    updated_record = dict(
                        records_by_employee[employee_id]
                    )
                    updated_record["status"] = "absent"
                    final_records = [
                        r for r in final_records
                        if r["employee_id"] != employee_id
                    ]
                    final_records.append(updated_record)

        else:
            final_records = get_attendance_records(today_str)

        # 6. Calculate summary
        checked_in_employees = {
            record["employee_id"]
            for record in final_records
            if record["employee_id"] in all_employee_ids
            and has_clocked_in(record)
        }

        final_absent_count = len(
            all_employee_ids - checked_in_employees
        )

        summary_data = {
            "date": today_str,
            "total_employees": len(all_employee_ids),
            "present_or_late": len(checked_in_employees),
            "total_absent": final_absent_count,
            "records": final_records
        }

        # 7. Upload daily summary to S3
        file_key = f"summaries/daily-{today_str}.json"

        if not dry_run:
            s3.put_object(
                Bucket=BUCKET_NAME,
                Key=file_key,
                Body=json.dumps(
                    summary_data,
                    default=str,
                    indent=2
                ),
                ContentType="application/json"
            )

            print(
                f"Daily summary uploaded to "
                f"s3://{BUCKET_NAME}/{file_key}"
            )
        else:
            print(
                "[DRY RUN] S3 summary upload skipped."
            )

        # 8. Return result
        result = {
            "message": "EOD job completed successfully",
            "date": today_str,
            "total_employees": len(all_employee_ids),
            "present_or_late": len(checked_in_employees),
            "absent_count": final_absent_count,
            "absent_marked": absent_marked,
            "dry_run": dry_run
        }

        print(json.dumps(result, indent=2))

        return {
            "statusCode": 200,
            "body": json.dumps(result)
        }

    except Exception as error:
        print(f"EOD job failed: {str(error)}")
        raise
