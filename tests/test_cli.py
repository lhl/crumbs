"""Command registration, transaction lifetimes and isolation on generated stores."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from crumbs import cli, config, db, pipeline, sources


class CommandTests(TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, DATA_DIR=self.store, DB_PATH=self.store / "synthetic.db"))
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.err = self.enterContext(redirect_stderr(StringIO()))

    def test_every_registered_reader_and_stage_has_an_individual_command(self):
        parser = cli.parser()
        for source in sources.SOURCES:
            for cmd in source.commands:
                with self.subTest(cmd.name):
                    self.assertIn(cmd.name, parser.format_help())
                    with self.assertRaises(SystemExit) as help_exit:
                        parser.parse_args([cmd.name, "--help"])
                    self.assertEqual(help_exit.exception.code, 0)
        for stage in pipeline.stages():
            with self.subTest(stage.name):
                args = parser.parse_args([stage.name])
                self.assertEqual(args.stage.name, stage.name)
                self.assertTrue(args.needs_store)
                self.assertEqual(cli.main([stage.name]), 0)
                self.assertIn(stage.name + ":", self.out.getvalue())
        self.assertEqual(cli.main(["run", "--no-inference"]), 0)
        with sqlite3.connect(config.DB_PATH) as conn:
            self.addCleanup(conn.close)
            self.assertEqual(pipeline.stale_stages(conn), [])

    def test_commands_close_connections_on_success_and_invalid_arguments(self):
        for arguments in (["stats"], ["run", "--workers", "0"]):
            with self.subTest(arguments):
                conn = db.connect(config.DB_PATH)
                with patch.object(db, "connect", return_value=conn):
                    if arguments == ["stats"]:
                        self.assertEqual(cli.main(arguments), 0)
                    else:
                        with self.assertRaises(SystemExit) as failed:
                            cli.main(arguments)
                        self.assertEqual(failed.exception.code, 2)
                        self.assertIn("crumbs run", self.err.getvalue())
                        self.assertIn("workers must be at least 1", self.err.getvalue())
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")

    def test_servers_and_credential_reader_manage_their_own_resources(self):
        with patch.object(db, "connect", side_effect=AssertionError("unexpected DB open")), \
                patch("crumbs.label_server.serve") as label, patch("crumbs.api.serve") as api, \
                patch("crumbs.foursquare.import_credentials", return_value=False) as creds:
            self.assertEqual(cli.main(["label"]), 0)
            self.assertEqual(cli.main(["serve"]), 0)
            self.assertEqual(cli.main(["import-foursquare-credentials", "synthetic"]), 0)
            api.assert_called_once_with(host="127.0.0.1", port=8770)
            label.assert_called_once()
            creds.assert_called_once_with(Path("synthetic"))
            self.assertFalse(config.DB_PATH.exists())

    def test_system_errors_keep_private_paths_out_of_usage_message(self):
        with self.assertRaises(SystemExit):
            cli.main(["compare-models", "predictions=omit-missing-path"])
        self.assertNotIn("omit-missing-path", self.err.getvalue())
        self.assertIn("crumbs compare-models", self.err.getvalue())
