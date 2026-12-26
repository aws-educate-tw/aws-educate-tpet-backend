from datetime import timedelta

import boto3
import time_util

# create_email sets the schedule to fire one minute after scheduled_at, so a
# change made right before scheduled_at can't race the dispatch
SCHEDULE_TRIGGER_DELAY = timedelta(minutes=1)

# The fields of a GetSchedule response that UpdateSchedule accepts.
# UpdateSchedule replaces the whole schedule and resets every field it isn't
# given (ActionAfterCompletion would fall back to NONE, so the schedule would no
# longer delete itself after it fires), so all of them are sent back unchanged.
UPDATABLE_SCHEDULE_FIELDS = (
    "GroupName",
    "Description",
    "StartDate",
    "EndDate",
    "ScheduleExpressionTimezone",
    "State",
    "KmsKeyArn",
    "Target",
    "FlexibleTimeWindow",
    "ActionAfterCompletion",
)

scheduler_client = boto3.client("scheduler")


def parse_schedule_arn(schedule_arn: str) -> tuple[str, str]:
    """
    Get the group name and the schedule name from a schedule ARN.

    :param schedule_arn: arn:aws:scheduler:<region>:<account>:schedule/<group>/<name>
    :return: The group name and the schedule name
    """
    arn_parts = schedule_arn.split(":", 5)
    resource = arn_parts[5] if len(arn_parts) == 6 else ""
    resource_type, _, group_and_name = resource.partition("/")
    group_name, _, name = group_and_name.partition("/")

    if resource_type != "schedule" or not group_name or not name:
        raise ValueError(f"Invalid schedule ARN: {schedule_arn}")
    return group_name, name


def reschedule(schedule_arn: str, scheduled_at: str) -> None:
    """
    Move a schedule to fire one minute after the new scheduled_at, keeping
    every other setting of the schedule.

    :param schedule_arn: The ARN of the run's schedule
    :param scheduled_at: The new send time in ISO 8601 UTC
    """
    group_name, name = parse_schedule_arn(schedule_arn)
    schedule = scheduler_client.get_schedule(GroupName=group_name, Name=name)

    trigger_at = (
        time_util.parse_iso8601_to_datetime(scheduled_at) + SCHEDULE_TRIGGER_DELAY
    )
    unchanged_fields = {
        field: schedule[field]
        for field in UPDATABLE_SCHEDULE_FIELDS
        if field in schedule
    }
    scheduler_client.update_schedule(
        **unchanged_fields,
        Name=name,
        ScheduleExpression=f"at({trigger_at.strftime('%Y-%m-%dT%H:%M:%S')})",
    )


def delete_schedule(schedule_arn: str) -> bool:
    """
    Delete a schedule.

    :param schedule_arn: The ARN of the run's schedule
    :return: True if it was deleted, False if it no longer exists,
             e.g. it already fired and deleted itself
    """
    group_name, name = parse_schedule_arn(schedule_arn)
    try:
        scheduler_client.delete_schedule(GroupName=group_name, Name=name)
    except scheduler_client.exceptions.ResourceNotFoundException:
        return False
    return True
