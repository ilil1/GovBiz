"""Offline checks against committed migrations, independent of the working tree."""

import subprocess
import tempfile
import unittest
from pathlib import Path

import schema_compatibility as policy


def django(operation):
    return f"""from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('evaluations', '0047_prompt_experiments')]
    operations = [{operation}]
"""


ADD = "migrations.AddField(model_name='run', name='note', field=models.TextField(null=True))"


class MigrationPolicyTests(unittest.TestCase):
    def test_nullable_flyway_additions_only(self):
        sql = "-- label\nALTER TABLE item ADD COLUMN note VARCHAR(100) NULL, ADD COLUMN cost DECIMAL(10, 2) NULL;"
        self.assertTrue(policy.additive_sql(sql))
        self.assertTrue(policy.additive_sql("CREATE TABLE audit (id BIGINT PRIMARY KEY) ENGINE=InnoDB;"))
        self.assertFalse(policy.additive_sql("CREATE TABLE audit (id INT REFERENCES item(id));"))
        for extra in ("DROP TABLE item;", "ALTER TABLE item DROP COLUMN old;",
                      "ALTER TABLE item ADD COLUMN flag INT NOT NULL;",
                      "RENAME TABLE item TO other;", "DELETE FROM item;", "UPDATE item SET note=NULL;",
                      "ALTER TABLE item MODIFY note INT;", "/*!80000 DROP TABLE item */;"):
            with self.subTest(extra=extra):
                self.assertFalse(policy.additive_sql(sql + extra))

    def test_django_operations_are_parsed_without_execution(self):
        self.assertTrue(policy.additive_django(django(ADD)))
        self.assertTrue(policy.additive_django(django(
            "migrations.CreateModel(name='Audit', fields=[('id', models.BigAutoField(primary_key=True))])")))
        for operation in ("migrations.RunSQL('DROP TABLE item')", "migrations.RunPython(copy)",
                          "migrations.RemoveField(model_name='run', name='note')",
                          ADD.replace("null=True", "default=''"), ADD.replace("null=True", "null=False"),
                          ADD.replace("TextField", "ForeignKey"), ADD + ", migrations.AlterField()",
                          ADD.replace("null=True", "null=True, unique=True")):
            with self.subTest(operation=operation):
                self.assertFalse(policy.additive_django(django(operation)))
        self.assertFalse(policy.additive_django(django(ADD) + "\nraise RuntimeError()"))

    def test_per_service_history_is_immutable_and_append_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()

            def commit():
                git("add", ".")
                git("-c", "user.name=test", "-c", "user.email=test@example.org",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
                return git("rev-parse", "HEAD")

            git("init", "-q")
            for service in policy.SERVICES:
                ops = service == policy.OPS
                directory = root / "backend" / service / (
                    "apps/evaluations/migrations" if ops else "src/main/resources/db/migration")
                directory.mkdir(parents=True)
                old = directory / ("0047_prompt_experiments.py" if ops else "V47__existing.sql")
                old.write_text("historical content")
                base = commit()
                new = directory / ("0048_note.py" if ops else "V48__note.sql")
                new.write_text(django(ADD) if ops else "ALTER TABLE item ADD COLUMN note TEXT NULL;")
                head = commit()
                path = str(new.relative_to(root))
                policy.verify(root, service, base, head, [path])
                for name in ("0046_late.py", "0047_other.py") if ops else ("V46__late.sql", "V47__other.sql"):
                    late = directory / name
                    late.write_text(new.read_text())
                    with self.assertRaisesRegex(ValueError, "increasing"):
                        policy.verify(root, service, head, commit(), [str(late.relative_to(root))])
                new.write_text("changed")
                with self.assertRaisesRegex(ValueError, "edited"):
                    policy.verify(root, service, head, commit(), [path])
                new.unlink()
                with self.assertRaisesRegex(ValueError, "deleted"):
                    policy.verify(root, service, head, commit(), [path])
