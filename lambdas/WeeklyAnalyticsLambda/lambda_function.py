import json
import os
from datetime import datetime, timedelta
import boto3
from boto3.dynamodb.conditions import Attr

s3 = boto3.client('s3')
ses = boto3.client('ses')
dynamodb = boto3.resource('dynamodb')

TABLE_NAME = os.environ.get('TABLE_NAME', 'AttendanceTable')
BUCKET_NAME = os.environ.get('BUCKET_NAME', 'attendance-system-backend-storage-12345')
SENDER_EMAIL = os.environ.get('SENDER_EMAIL')
RECIPIENT_EMAIL = os.environ.get('RECIPIENT_EMAIL')

table = dynamodb.Table(TABLE_NAME)

def build_html_email(start_str, end_str, total_records, present_count, present_pct, late_count, late_pct, absent_count, absent_pct, file_key):
    return f"""
    <html>
    <body style="font-family: Arial, sans-serif; background-color: #f4f6f9; padding: 20px; color: #333;">
        <div style="max-width: 600px; margin: auto; background: #ffffff; border-radius: 8px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,0.08);">
            <div style="background-color: #1e293b; color: #ffffff; padding: 24px; text-align: center;">
                <h2 style="margin: 0; font-size: 22px;">Weekly Attendance Analytics</h2>
                <p style="margin: 6px 0 0; font-size: 14px; color: #cbd5e1;">{start_str} &mdash; {end_str}</p>
            </div>
            
            <div style="padding: 24px;">
                <p style="font-size: 15px; margin-top: 0;">Here is the 7-day attendance summary across <strong>{total_records}</strong> total logged entries:</p>
                
                <table style="width: 100%; border-collapse: collapse; margin: 20px 0;">
                    <thead>
                        <tr style="background-color: #f8fafc; border-bottom: 2px solid #e2e8f0;">
                            <th style="text-align: left; padding: 12px; font-size: 13px; color: #64748b;">STATUS</th>
                            <th style="text-align: center; padding: 12px; font-size: 13px; color: #64748b;">COUNT</th>
                            <th style="text-align: right; padding: 12px; font-size: 13px; color: #64748b;">RATE</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr style="border-bottom: 1px solid #e2e8f0;">
                            <td style="padding: 12px; font-weight: bold; color: #16a34a;">Present</td>
                            <td style="padding: 12px; text-align: center;">{present_count}</td>
                            <td style="padding: 12px; text-align: right; font-weight: bold;">{round(present_pct, 2)}%</td>
                        </tr>
                        <tr style="border-bottom: 1px solid #e2e8f0;">
                            <td style="padding: 12px; font-weight: bold; color: #d97706;">Late</td>
                            <td style="padding: 12px; text-align: center;">{late_count}</td>
                            <td style="padding: 12px; text-align: right; font-weight: bold;">{round(late_pct, 2)}%</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px; font-weight: bold; color: #dc2626;">Absent</td>
                            <td style="padding: 12px; text-align: center;">{absent_count}</td>
                            <td style="padding: 12px; text-align: right; font-weight: bold;">{round(absent_pct, 2)}%</td>
                        </tr>
                    </tbody>
                </table>

                <div style="background-color: #f1f5f9; padding: 12px 16px; border-radius: 6px; font-size: 12px; color: #475569;">
                    <strong>Archive Location:</strong> s3://{BUCKET_NAME}/{file_key}
                </div>
            </div>
            
            <div style="background-color: #f8fafc; padding: 14px; text-align: center; font-size: 12px; color: #94a3b8; border-top: 1px solid #e2e8f0;">
                Automated Report &bull; Serverless Attendance System
            </div>
        </div>
    </body>
    </html>
    """

def lambda_handler(event, context):
    today = datetime.utcnow().date()
    start_date = today - timedelta(days=6)
    
    start_str = start_date.strftime('%Y-%m-%d')
    end_str = today.strftime('%Y-%m-%d')
    
    print(f"Calculating weekly analytics from {start_str} to {end_str}")

    try:
        response = table.scan(
            FilterExpression=Attr('date').between(start_str, end_str)
        )
        items = response.get('Items', [])
        
        while 'LastEvaluatedKey' in response:
            response = table.scan(
                FilterExpression=Attr('date').between(start_str, end_str),
                ExclusiveStartKey=response['LastEvaluatedKey']
            )
            items.extend(response.get('Items', []))

        total_records = len(items)
        if total_records == 0:
            print("No attendance records found for the past 7 days.")
            return {"statusCode": 200, "body": "No records found for analytics."}

        present_count = sum(1 for item in items if item.get('status') == 'present')
        late_count = sum(1 for item in items if item.get('status') == 'late')
        absent_count = sum(1 for item in items if item.get('status') == 'absent')

        present_pct = (present_count / total_records) * 100
        late_pct = (late_count / total_records) * 100
        absent_pct = (absent_count / total_records) * 100

        analytics_report = {
            "window_start": start_str,
            "window_end": end_str,
            "total_logs": total_records,
            "metrics": {
                "present": present_count,
                "present_percentage": round(present_pct, 2),
                "late": late_count,
                "late_percentage": round(late_pct, 2),
                "absent": absent_count,
                "absent_percentage": round(absent_pct, 2)
            },
            "generated_at": datetime.utcnow().isoformat()
        }

        # 1. Save JSON report to S3
        file_key = f"analytics/weekly-report-{end_str}.json"
        s3.put_object(
            Bucket=BUCKET_NAME,
            Key=file_key,
            Body=json.dumps(analytics_report, indent=2),
            ContentType='application/json'
        )
        print(f"Weekly analytics saved to s3://{BUCKET_NAME}/{file_key}")

        # 2. Send HTML Email via SES
        if SENDER_EMAIL and RECIPIENT_EMAIL:
            html_body = build_html_email(
                start_str, end_str, total_records,
                present_count, present_pct,
                late_count, late_pct,
                absent_count, absent_pct,
                file_key
            )
            
            ses.send_email(
                Source=SENDER_EMAIL,
                Destination={'ToAddresses': [RECIPIENT_EMAIL]},
                Message={
                    'Subject': {'Data': f"Weekly Attendance Report ({start_str} to {end_str})"},
                    'Body': {
                        'Html': {'Data': html_body},
                        'Text': {'Data': f"Weekly Attendance Report ({start_str} to {end_str}): Present {round(present_pct, 2)}%, Late {round(late_pct, 2)}%, Absent {absent_count}."}
                    }
                }
            )
            print(f"HTML report sent to {RECIPIENT_EMAIL}")

        return {
            "statusCode": 200,
            "body": json.dumps(analytics_report, indent=2)
        }

    except Exception as e:
        print(f"Error generating weekly analytics: {str(e)}")
        raise e