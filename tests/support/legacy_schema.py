"""Construct historical layouts only in disposable synthetic migration tests."""


def remove_v49_guards_for_fixture(connection):
    # A pre-49 fixture must not carry constraints that did not exist then.
    # Never expose this helper through application/maintenance code.
    for name in (
        "mattermost_retired_broker_no_enable",
        "octop_schema_floor_update",
        "octop_schema_floor_insert",
        "octop_schema_floor_delete",
    ):
        connection.execute(f"DROP TRIGGER IF EXISTS {name}")


def prepare_pre49_fixture(connection):
    """Remove later schema objects before a disposable test rewinds its version."""
    remove_v49_guards_for_fixture(connection)
    connection.execute("DROP TABLE IF EXISTS procurement_requests")
    connection.execute("DROP TABLE IF EXISTS wecom_directory_departments")
    connection.execute("DROP TABLE IF EXISTS wecom_directory_settings")
    connection.execute("DROP TABLE IF EXISTS wecom_directory_members")
    connection.execute("DROP TABLE IF EXISTS wecom_directory_snapshots")
    connection.execute("DROP TABLE IF EXISTS goal_handoffs")
