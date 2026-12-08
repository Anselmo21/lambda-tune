"""Db2 driver with the interface of PostgresDriver."""

import json
import logging
import math
import os
import re
import time

from collections import defaultdict

import ibm_db
import ibm_db_dbi

from .driver import Driver

# The optimized statement names each base table as SCHEMA.TABLE AS Qn
_TABLE_ALIAS = re.compile(r"\w+\.(\w+) AS (Q\d+)")

# A column equality join as EXPLAIN_PREDICATE prints it like (Q7.ID = Q12.MOVIE_ID)
_JOIN_PREDICATE = re.compile(r"\((Q\d+)\.(\w+) = (Q\d+)\.(\w+)\)")

# UPDATE DB CFG and UPDATE DBM CFG are CLP commands that SQL can only run through ADMIN_CMD
_CFG_COMMAND = re.compile(r"UPDATE\s+(DB|DBM|DATABASE)\s", re.IGNORECASE)


class Db2Driver(Driver):
    """Runs the workload and the configuration changes on one Db2 database."""

    def __init__(self, conf):
        """Connect to the database.

        Args:
            conf: The database name and the DB2 section of config.ini.
        """
        self.config = conf

        # Maps each scope and name to its value before set_configuration changed it
        self.original_config = dict()

        self.connect()

    def connect(self):
        """Open an autocommit connection whose current schema holds the benchmark tables."""
        # Empty credentials make Db2 authenticate the operating system user
        self.conn = ibm_db_dbi.connect(self.config["db"], self.config["user"] or "", self.config["password"] or "")
        self.conn.set_autocommit(True)
        self.cursor = self.conn.cursor()

        if self.config["schema"]:
            self.cursor.execute(f"SET SCHEMA {self.config['schema']}")

    def get_cursor(self):
        """Return the cursor of the current connection."""
        return self.cursor

    def explain(self, query, execute=True, timeout=None, results_path=None):
        """Run a query and time it until its last row is fetched.

        Args:
            query: The query text.
            execute: Whether to run the query at all.
            timeout: Time limit in milliseconds where None means no limit.
            results_path: Where to write the result as JSON.

        Returns:
            The run time in milliseconds under execTime or TIMEOUT when the query fails.
        """
        duration = None

        if execute:
            # ibm_db applies the timeout only per statement in whole seconds and zero means no limit
            options = {ibm_db.SQL_ATTR_QUERY_TIMEOUT: math.ceil(timeout / 1000) if timeout else 0}
            start = time.time()

            try:
                stmt = ibm_db.exec_immediate(self.conn.conn_handler, query, options)

                # fetch_tuple raises when the timeout cancels the query while fetch_row ends quietly
                while ibm_db.fetch_tuple(stmt):
                    pass

                duration = (time.time() - start) * 1_000
            except Exception as e:
                logging.warning(e)
                duration = "TIMEOUT"

        out = {
            "execTime": duration
        }

        if results_path:
            json.dump(out, open(results_path, "w+"), indent=2)

        return out

    def get_join_conditions(self, queries):
        """Explain each query and collect the column equality joins of its plan.

        Args:
            queries: Pairs of query id and query text.

        Returns:
            The join conditions with their counts and join costs in the format of extract_conditions.
        """
        # EXPLAIN falls back to the SYSTOOLS explain tables when the session user has none
        self.cursor.execute("SELECT COALESCE(MAX(TABSCHEMA), 'SYSTOOLS') FROM SYSCAT.TABLES "
                            "WHERE TABSCHEMA = SESSION_USER AND TABNAME = 'EXPLAIN_INSTANCE'")
        explain_schema = self.cursor.fetchone()[0].strip()

        join_conditions = defaultdict(int)
        join_cost_estimations = dict()

        for query_id, query in queries:
            try:
                self.cursor.execute(f"EXPLAIN PLAN FOR {query}")
            except Exception as e:
                logging.warning(f"Failed to explain {query_id}: {e}")
                continue

            self.cursor.execute(f"SELECT MAX(EXPLAIN_TIME) FROM {explain_schema}.EXPLAIN_INSTANCE")
            explain_time = self.cursor.fetchone()[0]

            self.cursor.execute(f"SELECT STATEMENT_TEXT FROM {explain_schema}.EXPLAIN_STATEMENT "
                                f"WHERE EXPLAIN_TIME = ? AND EXPLAIN_LEVEL = 'P'", (explain_time,))
            aliases = {alias: table for table, alias in _TABLE_ALIAS.findall(self.cursor.fetchone()[0])}

            self.cursor.execute(f"""
                SELECT P.PREDICATE_TEXT, O.TOTAL_COST
                FROM {explain_schema}.EXPLAIN_PREDICATE P
                JOIN {explain_schema}.EXPLAIN_OPERATOR O
                  ON O.EXPLAIN_TIME = P.EXPLAIN_TIME AND O.OPERATOR_ID = P.OPERATOR_ID
                WHERE P.EXPLAIN_TIME = ? AND P.HOW_APPLIED = 'JOIN'
            """, (explain_time,))

            for predicate, cost in self.cursor.fetchall():
                match = _JOIN_PREDICATE.fullmatch(predicate)

                if not match:
                    continue

                left_alias, left_col, right_alias, right_col = match.groups()

                # A join on a derived table has no base table column to index
                if left_alias not in aliases or right_alias not in aliases:
                    continue

                # Db2 keeps identifiers in uppercase so they are lowered to match the queries
                cond = f"{aliases[left_alias]}.{left_col} = {aliases[right_alias]}.{right_col}".lower()

                join_conditions[cond] += 1
                join_cost_estimations[cond] = cost

        return [[d, join_conditions[d], join_cost_estimations[d]] for d in join_conditions]

    def get_table_cardinalities(self) -> dict:
        """Read the row count of each table in the current schema from the catalog.

        Returns:
            The CARD of each table where -1 means the table has no statistics.
        """
        # Lowercase names match the tables in the LLM index statements
        self.cursor.execute("SELECT LOWER(TABNAME), CARD FROM SYSCAT.TABLES "
                            "WHERE TABSCHEMA = CURRENT SCHEMA AND TYPE = 'T'")

        return dict(self.cursor.fetchall())

    def get_all_indexes(self):
        """List the indexes in the current schema that no primary key or unique constraint needs.

        Returns:
            The index names.
        """
        self.cursor.execute("SELECT INDNAME FROM SYSCAT.INDEXES "
                            "WHERE INDSCHEMA = CURRENT SCHEMA AND SYSTEM_REQUIRED = 0")

        return [d[0] for d in self.cursor.fetchall()]

    def drop_all_non_pk_indexes(self):
        """Drop every index that get_all_indexes lists."""
        for index in self.get_all_indexes():
            logging.info(f"Dropping index: {index}")
            self.cursor.execute(f"DROP INDEX {index}")

    def set_configuration(self, config, restart=True, reset=False):
        """Apply configuration commands and remember the values they replace.

        Args:
            config: SQL statements and UPDATE DB CFG or UPDATE DBM CFG commands.
            restart: Whether to restart the instance so that every change takes effect.
            reset: Whether to restore the previous configuration first.
        """
        if reset:
            self.reset_configuration(restart_system=False)

        # Special registers like CURRENT DEGREE last one connection so they wait for the reconnect
        session_config = [cf for cf in config if cf.upper().startswith("SET ")]
        config_before = self.get_current_global_config()

        for cf in config:
            if cf not in session_config:
                self.run_config_command(cf)

        config_after = self.get_current_global_config()

        for scope in config_before:
            for name, value in config_before[scope].items():
                if config_after[scope][name] != value:
                    # A parameter changed twice keeps the value from before the first change
                    self.original_config.setdefault((scope, name), value)

        if restart:
            Db2Driver.restart_system()
            self.connect()

        for cf in session_config:
            self.run_config_command(cf)

    def reset_configuration(self, restart_system=True):
        """Restore the values that set_configuration replaced and reconnect.

        Args:
            restart_system: Whether to restart the instance before reconnecting.
        """
        for (scope, name), value in self.original_config.items():
            if scope == "BUFFERPOOL":
                self.run_config_command(f"ALTER BUFFERPOOL {name} SIZE {value}")
            else:
                self.run_config_command(f"UPDATE {scope} USING {name} {value}")

        self.original_config.clear()

        if restart_system:
            Db2Driver.restart_system()

        self.connect()

    def run_config_command(self, command):
        """Run one configuration command and log a warning when Db2 rejects it.

        Args:
            command: An SQL statement or an UPDATE DB CFG or UPDATE DBM CFG command.
        """
        logging.info("Setting config: " + command)

        try:
            if _CFG_COMMAND.match(command):
                # ADMIN_CMD rejects a trailing semicolon
                self.cursor.callproc("SYSPROC.ADMIN_CMD", (command.rstrip("; "),))
            else:
                self.cursor.execute(command)
        except Exception as e:
            logging.warning(e)

    def get_current_global_config(self):
        """Read the database and instance configuration and the buffer pool sizes.

        Returns:
            Values keyed by name under the scopes DB CFG and DBM CFG and BUFFERPOOL.
        """
        config = dict()

        for scope, view in [("DB CFG", "SYSIBMADM.DBCFG"), ("DBM CFG", "SYSIBMADM.DBMCFG")]:
            # Deferred values are the ones on disk that the next restart loads
            self.cursor.execute(f"SELECT NAME, DEFERRED_VALUE, DEFERRED_VALUE_FLAGS FROM {view}")

            # Restoring an AUTOMATIC parameter needs the keyword after its value
            config[scope] = {name: f"{value} AUTOMATIC" if flags == "AUTOMATIC" else value
                             for name, value, flags in self.cursor.fetchall()}

        # NPAGES is -2 for a buffer pool that Db2 sizes itself
        self.cursor.execute("SELECT BPNAME, NPAGES FROM SYSCAT.BUFFERPOOLS")
        config["BUFFERPOOL"] = {name: "AUTOMATIC" if pages == -2 else pages
                                for name, pages in self.cursor.fetchall()}

        return config

    @staticmethod
    def restart_system():
        """Restart the Db2 instance and end every connection to it."""
        logging.info("Restarting Db2")
        # db2start runs even when db2stop fails on an instance that is already down
        os.popen("db2stop force; db2start").read()
        logging.info("Done!")
