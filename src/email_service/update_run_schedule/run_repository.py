import datetime  # Added for parsing timestamp strings
import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import boto3
import time_util
from run_status_enum import RunStatus

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

JSONB_COLUMNS = {
    "attachment_file_ids",
    "attachment_files",
    "bcc",
    "cc",
    "recipients",
    "sender",
    "spreadsheet_file",
    "template_file",
}
TIMESTAMP_COLUMNS = {
    "created_at",
    "scheduled_at",
    "dispatched_at",
}  # Added for consistency

DATABASE_NAME = os.environ["DATABASE_NAME"]
RDS_CLUSTER_ARN = os.environ["RDS_CLUSTER_ARN"]
RDS_CLUSTER_MASTER_USER_SECRET_ARN = os.environ["RDS_CLUSTER_MASTER_USER_SECRET_ARN"]


def parse_field(col_name, field):
    """
    Parse field values returned by RDS Data API

    :param col_name: Field name
    :param field: Field value returned by RDS Data API
    :return: Converted Python type value
    """
    # Handle NULL values
    if "isNull" in field and field["isNull"]:
        return None

    # Handle basic types
    if "stringValue" in field:
        value = field["stringValue"]
        if col_name in TIMESTAMP_COLUMNS:
            try:
                # RDS Data API typically returns timestamps like 'YYYY-MM-DD HH:MM:SS.microseconds' or 'YYYY-MM-DD HH:MM:SS'
                # Try parsing with microseconds first
                dt_obj = datetime.datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
            except ValueError:
                # If parsing with microseconds fails, try without
                try:
                    dt_obj = datetime.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
                except ValueError as e:
                    logger.error(
                        "Could not parse timestamp string '%s' for column '%s': %s",
                        value,
                        col_name,
                        e,
                    )
                    return value  # Return original string if parsing fails
            return time_util.format_time_to_iso8601(dt_obj)
        elif col_name in JSONB_COLUMNS:
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value
    elif "longValue" in field:
        return field["longValue"]
    elif "doubleValue" in field:
        return field["doubleValue"]
    elif "booleanValue" in field:
        return field["booleanValue"]
    elif "blobValue" in field:
        return field["blobValue"]

    # Handle array types
    elif "arrayValue" in field:
        array = field["arrayValue"]

        # Handle various array types
        if "stringValues" in array:
            return array["stringValues"]
        elif "longValues" in array:
            return array["longValues"]
        elif "doubleValues" in array:
            return array["doubleValues"]
        elif "booleanValues" in array:
            return array["booleanValues"]
        elif "arrayValues" in array:
            # Recursively process nested arrays
            return [parse_field(col_name, v) for v in array["arrayValues"]]
        # Empty array
        return []

    # If type cannot be identified, return the original field
    return field


# Custom JSON encoder to handle Decimal types
class DecimalEncoder(json.JSONEncoder):
    """Custom JSON encoder for Decimal objects."""

    def default(self, o: object) -> object:
        if isinstance(o, Decimal):
            return float(o)
        return super().default(o)


class RunRepositoryError(Exception):
    """Run task repository error"""

    def __init__(self, message, sql=None, params=None, original_exception=None):
        super().__init__(message)
        self.sql = sql
        self.params = params
        self.original_exception = original_exception


class RunRepository:
    """Repository class for managing runs in PostgreSQL"""

    def __init__(self):
        """
        Initialize the repository with RDS Data API client.
        """
        self._rds_data = boto3.client("rds-data")
        self._database_name = DATABASE_NAME
        self._resource_arn = RDS_CLUSTER_ARN
        self._secret_arn = RDS_CLUSTER_MASTER_USER_SECRET_ARN

    def get_run_by_id(self, run_id: str) -> dict | None:
        """
        Retrieve a run by its ID from the PostgreSQL database.

        :param run_id: The ID of the run to retrieve
        :return: The run item, or None if not found
        """
        try:
            sql = "SELECT * FROM runs WHERE run_id = :run_id"
            params = [
                {"name": "run_id", "value": {"stringValue": run_id}},
            ]

            results = self._execute(sql, params, fetch=True)
            return results[0] if results else None
        except Exception as e:
            logger.error("Error getting run by ID: %s", e)
            return None

    def get_run_schedule(self, run_id: str) -> dict | None:
        """
        Get the fields needed to check and change the schedule of a run.

        Unlike get_run_by_id, a database error is raised, so it can't be
        mistaken for a run that doesn't exist. registration_deadline is
        formatted as ISO 8601, because the scheduled_at validation only
        accepts that format.

        :param run_id: The ID of the run
        :return: run_type, status, schedule_arn and registration_deadline,
                 or None if the run doesn't exist
        """
        try:
            sql = """
                SELECT run_type, status, schedule_arn, registration_deadline
                FROM runs
                WHERE run_id = :run_id
            """
            params = [self._create_param("run_id", run_id)]

            results = self._execute(sql, params, fetch=True)
        except Exception as e:
            logger.error("Error getting run schedule: %s", e)
            raise RunRepositoryError(
                "Error getting run schedule", sql, params, e
            ) from e

        if not results:
            return None

        run = results[0]
        if run["registration_deadline"]:
            run["registration_deadline"] = self._format_timestamp(
                run["registration_deadline"]
            )
        return run

    def upsert_run(self, run: dict) -> str | None:
        """
        Insert or update a run in the PostgreSQL database.

        :param run: The run item to save
        :return: The ID of the saved run, or None if an error occurred
        """
        try:
            # Ensure creation time exists
            if "created_at" not in run:
                run["created_at"] = time_util.get_current_utc_time()

            # Generate year, month, day fields from creation time
            if "created_at" in run and (
                "created_year" not in run
                or "created_year_month" not in run
                or "created_year_month_day" not in run
            ):
                created_date = time_util.parse_iso8601_to_datetime(run["created_at"])
                run["created_year"] = created_date.strftime("%Y")
                run["created_year_month"] = created_date.strftime("%Y-%m")
                run["created_year_month_day"] = created_date.strftime("%Y-%m-%d")

            # Handle JSONB fields
            for column in JSONB_COLUMNS:
                if column in run and not isinstance(run[column], str):
                    run[column] = json.dumps(
                        run[column], cls=DecimalEncoder
                    )  # Use DecimalEncoder

            # Create SQL
            columns = list(run.keys())
            columns_str = ", ".join(columns)
            placeholders = ", ".join(f":{k}" for k in columns)

            # For UPDATE part, exclude run_id as primary key
            update_cols = [k for k in columns if k != "run_id"]
            update_str = ", ".join(f"{k} = EXCLUDED.{k}" for k in update_cols)

            sql = f"""
                INSERT INTO runs ({columns_str})
                VALUES ({placeholders})
                ON CONFLICT (run_id)
                DO UPDATE SET {update_str}
            """

            # Create parameters
            params = []
            for k, v in run.items():
                params.append(self._create_param(k, v))

            # Execute query
            self._execute(sql, params)
            return run["run_id"]
        except Exception as e:
            logger.error("Error upserting run: %s", e)
            return None

    def delete_run(self, run_id: str) -> None:
        """
        Delete a run by its ID from the PostgreSQL database.

        :param run_id: The ID of the run to delete
        """
        try:
            sql = "DELETE FROM runs WHERE run_id = :run_id"
            params = [
                {"name": "run_id", "value": {"stringValue": run_id}},
            ]

            self._execute(sql, params)
        except Exception as e:
            logger.error("Error deleting run: %s", e)

    def increment_success_email_count(self, run_id: str) -> None:
        """
        Increment the success_email_count for a run in the PostgreSQL database.

        :param run_id: The run ID to update
        """
        try:
            sql = """
                UPDATE runs
                SET success_email_count = success_email_count + 1
                WHERE run_id = :run_id
            """
            params = [
                {"name": "run_id", "value": {"stringValue": run_id}},
            ]

            self._execute(sql, params)
        except Exception as e:
            logger.error("Error updating success_email_count: %s", e)
            raise RunRepositoryError(
                "Error incrementing success email count", sql, params, e
            ) from e

    def update_run(self, run_id: str, update_data: dict) -> bool:
        """
        Update specific fields of a run in the PostgreSQL database.

        :param run_id: The ID of the run to update
        :param update_data: Dictionary containing fields to update
        :return: True if successful, False otherwise
        """
        try:
            # Handle JSONB fields
            for column in JSONB_COLUMNS:
                if column in update_data and not isinstance(update_data[column], str):
                    update_data[column] = json.dumps(
                        update_data[column], cls=DecimalEncoder
                    )  # Use DecimalEncoder

            # Build SET clause
            set_clauses = []
            params = []

            for key, value in update_data.items():
                set_clauses.append(f"{key} = :{key}")
                params.append(self._create_param(key, value))

            # Add run_id parameter
            params.append({"name": "run_id", "value": {"stringValue": run_id}})

            # Build SQL
            sql = f"UPDATE runs SET {', '.join(set_clauses)} WHERE run_id = :run_id"

            # Execute update
            self._execute(sql, params)
            return True
        except Exception as e:
            logger.error("Error updating run: %s", e)
            return False

    @contextmanager
    def transaction(self) -> Iterator[str]:
        """
        Run several database updates as one: either all of them are saved, or
        none.

        Every SQL statement is a separate request to RDS Data API, so each
        update that belongs to the transaction has to be given the transaction
        ID. The updates are committed at the end of the with block, or rolled
        back if anything in the block raises.

        :return: The transaction ID to pass to the repository methods
        """
        transaction_id = self._begin_transaction()

        try:
            yield transaction_id
        except Exception:
            self._rollback_transaction(transaction_id)
            raise

        self._commit_transaction(transaction_id)

    # The three updates below only apply while the run is still SCHEDULED, the
    # same condition dispatch_scheduled_run uses to claim a run, so a run can't
    # be changed after it has been dispatched. _execute doesn't return how many
    # records were updated, so RETURNING tells whether the condition matched.

    def update_scheduled_at(
        self, run_id: str, scheduled_at: str, transaction_id: str
    ) -> bool:
        """
        Save the new send time of a SCHEDULED run. Other updates of the run have
        to wait until the transaction ends.

        :param run_id: The ID of the run
        :param scheduled_at: The new send time in ISO 8601 UTC
        :param transaction_id: The ID of the transaction to run the update in
        :return: True if the run was SCHEDULED and got updated, False otherwise
        """
        try:
            sql = """
                UPDATE runs
                SET scheduled_at = :scheduled_at
                WHERE run_id = :run_id AND status = :scheduled_status
                RETURNING run_id
            """
            params = [
                self._create_param("scheduled_at", scheduled_at),
                self._create_param("run_id", run_id),
                self._create_param("scheduled_status", RunStatus.SCHEDULED.value),
            ]

            return bool(
                self._execute(sql, params, fetch=True, transaction_id=transaction_id)
            )
        except Exception as e:
            logger.error("Error updating scheduled_at: %s", e)
            raise RunRepositoryError(
                "Error updating scheduled_at", sql, params, e
            ) from e

    def claim_scheduled_run(self, run_id: str) -> bool:
        """
        Move a SCHEDULED run to SENDING and record when it was dispatched. It is
        the same update as claim_scheduled_run in dispatch_scheduled_run, so
        only one of the two Lambdas can claim the run.

        :param run_id: The ID of the run to claim
        :return: True if the run was SCHEDULED and is now SENDING, False otherwise
        """
        try:
            sql = """
                UPDATE runs
                SET status = :sending_status, dispatched_at = :dispatched_at
                WHERE run_id = :run_id AND status = :scheduled_status
                RETURNING run_id
            """
            params = [
                self._create_param("sending_status", RunStatus.SENDING.value),
                self._create_param("dispatched_at", time_util.get_current_utc_time()),
                self._create_param("run_id", run_id),
                self._create_param("scheduled_status", RunStatus.SCHEDULED.value),
            ]

            return bool(self._execute(sql, params, fetch=True))
        except Exception as e:
            logger.error("Error claiming scheduled run: %s", e)
            raise RunRepositoryError(
                "Error claiming scheduled run", sql, params, e
            ) from e

    def cancel_run(self, run_id: str, transaction_id: str) -> bool:
        """
        Move a SCHEDULED run to CANCELED. Its emails are canceled through
        EmailRepository in the same transaction.

        :param run_id: The ID of the run
        :param transaction_id: The ID of the transaction to run the update in
        :return: True if the run was SCHEDULED and is now CANCELED, False otherwise
        """
        try:
            sql = """
                UPDATE runs
                SET status = :canceled_status
                WHERE run_id = :run_id AND status = :scheduled_status
                RETURNING run_id
            """
            params = [
                self._create_param("canceled_status", RunStatus.CANCELED.value),
                self._create_param("run_id", run_id),
                self._create_param("scheduled_status", RunStatus.SCHEDULED.value),
            ]

            return bool(
                self._execute(sql, params, fetch=True, transaction_id=transaction_id)
            )
        except Exception as e:
            logger.error("Error canceling run: %s", e)
            raise RunRepositoryError("Error canceling run", sql, params, e) from e

    def revert_run_to_scheduled(self, run_id: str) -> bool:
        """
        Move a run that claim_scheduled_run moved to SENDING back to SCHEDULED,
        when dispatch_scheduled_run couldn't be started.

        Only before scheduled_at: the run's schedule fires one minute later and
        may then already be dispatching the run, so from scheduled_at on the run
        stays SENDING.

        :param run_id: The ID of the run
        :return: True if the run is SCHEDULED again, False otherwise
        """
        try:
            sql = """
                UPDATE runs
                SET status = :scheduled_status, dispatched_at = NULL
                WHERE run_id = :run_id AND status = :sending_status
                    AND scheduled_at > NOW()
                RETURNING run_id
            """
            params = [
                self._create_param("scheduled_status", RunStatus.SCHEDULED.value),
                self._create_param("run_id", run_id),
                self._create_param("sending_status", RunStatus.SENDING.value),
            ]

            return bool(self._execute(sql, params, fetch=True))
        except Exception as e:
            logger.error("Error reverting run to SCHEDULED: %s", e)
            raise RunRepositoryError(
                "Error reverting run to SCHEDULED", sql, params, e
            ) from e

    def list_runs(self, params):
        """
        Generic query method to list email tasks based on filter conditions

        :param params: Query parameters, may include filters, sorting and pagination
        :return: List of email tasks
        """
        # Build base SQL
        sql = "SELECT * FROM runs WHERE 1=1 "
        query_params = []

        # Add filter conditions
        sql, query_params = self._add_filtering_sql(
            sql=sql, params=query_params, query_params=params
        )

        # Add sorting
        # Define a whitelist of column names that are safe to use for sorting.
        # Ensure these columns actually exist in the 'runs' table and are suitable for sorting.
        ALLOWED_SORT_COLUMNS = {
            "run_id",
            "created_at",
        }  # You can extend this set with other valid column names

        sort_by_input = params.get("sort_by", "created_at")
        sort_order_input = params.get("sort_order", "DESC").upper()

        # Validate the sort_by parameter
        if sort_by_input in ALLOWED_SORT_COLUMNS:
            sort_by = sort_by_input
        else:
            logger.warning(
                "Invalid sort_by column '%s' provided. Defaulting to 'created_at'.",
                sort_by_input,
            )
            sort_by = "created_at"  # Default to a known safe column

        # Validate the sort_order parameter
        if sort_order_input in ["ASC", "DESC"]:
            sort_order = sort_order_input
        else:
            logger.warning(
                "Invalid sort_order value '%s' provided. Defaulting to 'DESC'.",
                sort_order_input,
            )
            sort_order = "DESC"  # Default to a known safe order

        sql += f" ORDER BY {sort_by} {sort_order}"

        # Add pagination
        sql, query_params = self._add_pagination_sql(
            sql=sql, params=query_params, query_params=params
        )

        # Execute query
        return self._execute(sql, query_params, fetch=True)

    def count_runs(self, params):
        """
        Count the number of email tasks that match the conditions

        :param params: Query parameters, may include filter conditions
        :return: Number of email tasks
        """
        sql = "SELECT COUNT(*) as count FROM runs WHERE 1=1 "
        query_params = []

        # Add filter conditions
        sql, query_params = self._add_filtering_sql(
            sql=sql, params=query_params, query_params=params
        )

        # Execute query
        result = self._execute(sql, query_params, fetch=True)
        return result[0]["count"] if result else 0

    def _add_filtering_sql(self, sql, params, query_params):
        """Add filter conditions to SQL statement"""
        # Extract filter conditions from query_params
        filters = query_params.get("filters", {})

        # Also use other parameters from query_params as filter conditions
        for key, value in query_params.items():
            if (
                key not in ("filters", "page", "limit", "sort_by", "sort_order")
                and value is not None
            ):
                filters[key] = value

        # Build WHERE clause
        for key, value in filters.items():
            if value is not None:
                sql += f" AND {key} = :{key}"
                params.append(self._create_param(key, value))

        return sql, params

    def _add_pagination_sql(self, sql, params, query_params):
        """Add pagination to SQL statement"""
        limit = int(query_params.get("limit", 10))
        page = int(query_params.get("page", 1))
        offset = (page - 1) * limit

        sql += " LIMIT :limit OFFSET :offset"
        params.append({"name": "limit", "value": {"longValue": limit}})
        params.append({"name": "offset", "value": {"longValue": offset}})

        return sql, params

    def _format_timestamp(self, value: str) -> str:
        """
        Format a timestamp returned by RDS Data API as ISO 8601, the same way
        parse_field formats the columns in TIMESTAMP_COLUMNS.

        :param value: Timestamp string such as 2026-08-20 01:00:00
        :return: ISO 8601 string such as 2026-08-20T01:00:00Z, or the value
                 unchanged if it can't be parsed
        """
        for timestamp_format in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                dt_obj = datetime.datetime.strptime(value, timestamp_format)
            except ValueError:
                continue
            return time_util.format_time_to_iso8601(dt_obj)

        logger.error("Could not parse timestamp string '%s'", value)
        return value

    def _create_param(self, key, value):
        """Create SQL parameter"""
        if value is None:
            return {"name": key, "value": {"isNull": True}}

        if isinstance(value, bool):
            return {"name": key, "value": {"booleanValue": value}}
        elif isinstance(value, int):
            return {"name": key, "value": {"longValue": value}}
        # For JSONB columns, 'value' should be a JSON string after json.dumps
        elif key in JSONB_COLUMNS and isinstance(
            value, str
        ):  # Check if key is in JSONB_COLUMNS
            return {
                "name": key,
                "value": {"stringValue": value},
                "typeHint": "JSON",
            }
        elif key in TIMESTAMP_COLUMNS and isinstance(value, str):
            # Assume value is an ISO 8601 string from time_util
            try:
                dt_obj = time_util.parse_iso8601_to_datetime(value)
                formatted_ts = time_util.format_datetime_for_rds(dt_obj)
                return {
                    "name": key,
                    "value": {"stringValue": formatted_ts},
                    "typeHint": "TIMESTAMP",
                }
            except ValueError:  # Should not happen if time_util is used consistently
                logger.warning(
                    "Could not parse timestamp string '%s' for key '%s'. Sending as string.",
                    value,
                    key,
                )
                return {"name": key, "value": {"stringValue": str(value)}}
        # Default to stringValue for other types
        else:
            return {"name": key, "value": {"stringValue": str(value)}}

    def _begin_transaction(self) -> str:
        """Start a transaction and return its ID"""
        try:
            response = self._rds_data.begin_transaction(
                resourceArn=self._resource_arn,
                secretArn=self._secret_arn,
                database=self._database_name,
            )
            return response["transactionId"]
        except Exception as e:
            logger.error("Error beginning transaction: %s", e)
            raise RunRepositoryError(
                "Error beginning transaction", original_exception=e
            ) from e

    def _commit_transaction(self, transaction_id: str) -> None:
        """Save all the updates of a transaction"""
        try:
            self._rds_data.commit_transaction(
                resourceArn=self._resource_arn,
                secretArn=self._secret_arn,
                transactionId=transaction_id,
            )
        except Exception as e:
            logger.error("Error committing transaction: %s", e)
            raise RunRepositoryError(
                "Error committing transaction", original_exception=e
            ) from e

    def _rollback_transaction(self, transaction_id: str) -> None:
        """
        Undo all the updates of a transaction.

        A failure is only logged, so it doesn't hide the error that caused the
        rollback. The updates are undone anyway: RDS Data API rolls back a
        transaction that hasn't been used for three minutes.
        """
        try:
            self._rds_data.rollback_transaction(
                resourceArn=self._resource_arn,
                secretArn=self._secret_arn,
                transactionId=transaction_id,
            )
        except Exception as e:
            logger.error("Error rolling back transaction: %s", e)

    def _execute(self, sql, parameters, fetch=False, transaction_id=None):
        """Execute SQL query, in a transaction if transaction_id is given"""
        try:
            if os.getenv("DEBUG_SQL", "false").lower() == "true":
                logger.debug("Executing SQL:\n%s\nParams:\n%s", sql, parameters)

            query_kwargs = {
                "resourceArn": self._resource_arn,
                "secretArn": self._secret_arn,
                "database": self._database_name,
                "sql": sql,
                "parameters": parameters,
                "includeResultMetadata": True if fetch else False,
            }

            if transaction_id:
                query_kwargs["transactionId"] = transaction_id

            response = self._rds_data.execute_statement(**query_kwargs)

            if not fetch:
                return None

            columns = [col["name"] for col in response["columnMetadata"]]
            return [
                {
                    col: parse_field(col, val)
                    for col, val in zip(columns, row, strict=False)
                }
                for row in response["records"]
            ]
        except Exception as e:
            logger.error(
                "SQL execution failed: %s\nSQL: %s\nParams: %s", e, sql, parameters
            )
            raise RunRepositoryError("SQL execution failed", sql, parameters, e) from e
