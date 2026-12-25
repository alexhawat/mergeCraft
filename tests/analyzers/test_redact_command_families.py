"""Password arguments are redacted for a whole tool family, and port options stay.

Every client of a listed database or registry family is covered by its name
pattern, wherever a command can stand: a shell line, a quoted script, a code
span or an argument list. Values are obviously fake placeholders.
"""

from __future__ import annotations

import time

import pytest

from mergecraft.analyzers.redact import redact_analyzer_output, redact_log_message, redact_secrets
from mergecraft.redaction_sentinel import REDACTION_SENTINEL

_PW = "canarypw1"

_SPELLINGS = (
    f'subprocess.run(["docker", "login", "--password", "{_PW}"])',
    f'subprocess.run(["docker", "login", "--password={_PW}"])',
    f"run(['client', '--password', '{_PW}'])",
    f"curl -su admin:{_PW} https://example.test",
    f"curl -sSu admin:{_PW} https://example.test",
    f"curl -sSLu admin:{_PW} x",
    f"curl -uadmin:{_PW} x",
    f"curl -suadmin:{_PW} x",
    f"curl -u 'admin:{_PW}' x",
    f"curl -U px:{_PW} x",
    f"curl --proxy-user px:{_PW} x",
    f"curl -kfsSLu admin:{_PW} x",
    f"curl -X POST -su admin:{_PW} x",
    f"curl example.test -u admin:{_PW}",
    f"sudo curl -su admin:{_PW} x",
    f"/usr/bin/curl -su admin:{_PW} x",
    f"curl \\\n  -su admin:{_PW} x",
    f"mysql -p{_PW} db",
    f"mysql -uroot -p{_PW} db",
    f"mysql -u root -p'{_PW}' db",
    f"mysqldump -uroot -p{_PW} d",
    f"mariadb -p{_PW}",
    f"mysqladmin -u root -p{_PW} ping",
    f"mysqlimport -p{_PW} d f",
    f"mariadb-dump -p{_PW} d",
    f"docker login -p {_PW}",
    f"docker login -u me -p {_PW} reg",
    f"docker login -u me -p{_PW} reg",
    f"docker login reg -u me -p={_PW}",
    f"docker login -u me --password {_PW}",
    f"docker login -u me --password={_PW}",
    f"podman login -p {_PW} x",
    f"docker --config /x login -u a -p {_PW}",
    f"buildah login -p {_PW} x",
    f"skopeo login -p {_PW} x",
    f"nerdctl login -p {_PW}",
    f"helm registry login x -u a -p {_PW}",
    f"az login --service-principal -u a -p {_PW} --tenant t",
    f"az acr login -n x -p {_PW}",
    f"https://{_PW}@github.com/a/b",
    f"git clone https://{_PW}@host/x.git",
    f"https://oauth2:{_PW}@host/x",
    f"https://:{_PW}@host",
    f"git+https://{_PW}@host/x.git",
    f"http://{_PW}@host:8080/x",
    f"redis://:{_PW}@h:6379",
    f"postgres://u:{_PW}@h/db",
    f"sshpass -p {_PW} ssh h",
    f"sshpass -p{_PW} ssh h",
    f"redis-cli -a {_PW}",
    f"mongosh -p {_PW}",
    f"mongosh -u a -p{_PW}",
    f"mongodump -p {_PW}",
    f"smbclient -U u%{_PW} //h/s",
    f"echo {_PW} | docker login -u a --password-stdin",
    f"echo -n '{_PW}' | docker login --password-stdin",
    f"printf '%s' {_PW} | docker login --password-stdin",
    f"docker login --password-stdin <<< {_PW}",
    f"psql 'password={_PW} host=h'",
    f"PGPASSWORD={_PW} psql",
    f"wget --password={_PW} x",
    f"wget --http-password={_PW} x",
    f"ftp://u:{_PW}@h/",
    f"kubectl login --token={_PW}",
    f"oc login -p {_PW}",
    f"npm login --_authToken={_PW}",
    f"curl -H 'X-Api-Key: {_PW}' x",
    f"curl -H 'Authorization: Bearer {_PW}'",
    f"curl --user admin:{_PW}",
    f"RUN docker login -u $U -p {_PW}",
    f"- run: mysql -h h -u r -p{_PW} < x.sql",
    f'subprocess.run(["curl","-su","admin:{_PW}"])',
    f'["mysql","-p{_PW}"]',
    f'["docker","login","-p","{_PW}"]',
    f"mysql --password={_PW}",
    f"mysql --password {_PW}",
)

_FAMILY_CLIENTS = (
    *(
        f"{tool} -u root -p{_PW} db"
        for tool in (
            "mysqladmin",
            "mysqlimport",
            "mysqlcheck",
            "mysqlshow",
            "mysql_upgrade",
            "mysqldump-8.4",
            "mysql.exe",
            "mariadb-dump",
            "mariadb-admin",
            "mariadb-backup",
        )
    ),
    *(
        f"{tool} -u root {option} --db app"
        for tool in ("mongo", "mongosh", "mongodump", "mongorestore", "mongoexport", "mongoimport")
        for option in (f"-p {_PW}", f"-p{_PW}", f"--password {_PW}", f"--password={_PW}")
    ),
    *(
        f"{tool} -u ci {option} registry.example.test"
        for tool in (
            "docker login",
            "podman login",
            "buildah login",
            "skopeo login",
            "nerdctl login",
            "oc login",
            "oras login",
            "helm registry login",
            "crane auth login",
        )
        for option in (f"-p {_PW}", f"-p{_PW}", f"--password {_PW}", f"--password={_PW}")
    ),
    f"redis-cli --pass {_PW} ping",
    f"psql --password={_PW}",
    f"pg_dump --password={_PW} db",
)

_PLACES = (
    f"mysqldump -u root -p{_PW} mysql",
    f"mongodump -p {_PW} --out mongo-backup",
    f"docker login -u docker -p {_PW} registry.example.test",
    f"ssh mongo1 mongodump -p {_PW}",
    "ssh mongo1 mongodump -p 12345678",
    f'sh -c "mysqldump -p{_PW} db"',
    f"kubectl exec db -- sh -c 'buildah login -p {_PW} x'",
    f"don't run mysqldump -p{_PW} here",
    f"Run `mysqldump -p{_PW}` first",
    f"mysqldump -h `cat host` -p{_PW} db",
    f'subprocess.run(["skopeo", "login", "-p", "{_PW}"])',
    f"run(['mysqladmin', '-u', 'root', '-p{_PW}'])",
    f'ENTRYPOINT ["sh", "-c", "mongodump -p {_PW}"]',
    f"echo {_PW} | buildah login -u ci --password-stdin registry.example.test",
    f"nerdctl login --password-stdin registry.example.test <<< {_PW}",
)

_READABLE = (
    "mkdir -p src/app",
    "mkdir mongo-data -p nested/path",
    "docker run -p 80:80 nginx",
    "docker run --name mongodb -p 27017:27017 mongo:7",
    "docker run --name mongo-db -p 127.0.0.1:27017:27017/tcp mongo:7",
    "docker run -d --name mysql -p 3306:3306 mysql:8",
    "podman run -p 8080:80 nginx",
    "nerdctl run -p 8080:80 nginx",
    "docker compose -p demo up",
    "ssh -p 22 host.example.test",
    "ssh mongo1 -p 2222",
    "scp -P 22 a host:b",
    "nc -p 8080 -l",
    "cp -p a b",
    "rsync -p a b",
    "psql -p 5432 db",
    "psql -h mongo-host -p 5432 db",
    "pg_dump -p 5432 db",
    "pg_restore -p5432 db",
    "redis-cli -h mongo-host -p 6379",
    "mysql -P 3306 -h host",
    "mysqladmin -u root -p ping",
    "mysqldump -p app_db",
    "docker login registry.example.test",
    "start mongodb, then docker run -p 80:80 nginx",
    "use a bearer token here",
    "`mongodump -h host -p` asks for the value",
    "`mongodb` keeps its files where `mkdir -p data` puts them",
    'subprocess.run(["mkdir", "-p", "src"])',
    'subprocess.run(["docker", "run", "-p", "80:80", "nginx"])',
)


@pytest.mark.parametrize("text", _SPELLINGS + _FAMILY_CLIENTS + _PLACES)
def test_password_argument_is_redacted(text: str) -> None:
    secret = "12345678" if "12345678" in text else _PW
    for rendered in (
        redact_secrets(text),
        redact_log_message(f"log line: {text}"),
        redact_analyzer_output(f"finding: {text}", tool_id="demo"),
    ):
        assert secret not in rendered
        assert REDACTION_SENTINEL in rendered


@pytest.mark.parametrize("text", _READABLE)
def test_port_and_directory_options_stay_readable(text: str) -> None:
    assert redact_secrets(text) == text
    assert redact_log_message(f"log line: {text}") == f"log line: {text}"


def test_only_the_password_is_replaced() -> None:
    assert (
        redact_secrets(f"Run `mysqldump -u root -p{_PW}` or `skopeo login -p {_PW} reg`.")
        == f"Run `mysqldump -u root -p{REDACTION_SENTINEL}` or "
        f"`skopeo login -p {REDACTION_SENTINEL} reg`."
    )
    assert (
        redact_secrets(f'["buildah", "login", "-p", "{_PW}", "reg"]')
        == f'["buildah", "login", "-p", "{REDACTION_SENTINEL}", "reg"]'
    )
    assert (
        redact_secrets(f'sh -c "mongodump -p {_PW} --db app" && ls')
        == f'sh -c "mongodump -p {REDACTION_SENTINEL} --db app" && ls'
    )
    assert (
        redact_secrets(f"sshpass -p {_PW} ssh -p 22 host.example.test")
        == f"sshpass -p {REDACTION_SENTINEL} ssh -p 22 host.example.test"
    )


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "Basic", "basic"])
@pytest.mark.parametrize("value", ["abc", _PW, "password", "aaaaaaaaaaaaaaaaaaaaaaaa"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Authorization: ", ""),
        ("authorization:", " next"),
        ("proxy-authorization: ", ""),
        ("curl -H 'Authorization: ", "' https://example.test"),
        ('{"Authorization": "', '", "a": 1}'),
        ('{\\"Authorization\\": \\"', '\\"}'),
        ('headers["Authorization"] = "', '"'),
    ],
    ids=["header", "no-space", "proxy", "curl", "json", "escaped-json", "assignment"],
)
def test_authorization_value_is_redacted_whatever_its_shape(
    scheme: str, value: str, before: str, after: str
) -> None:
    assert (
        redact_secrets(f"{before}{scheme} {value}{after}")
        == f"{before}{scheme} {REDACTION_SENTINEL}{after}"
    )


def test_command_scan_stays_linear() -> None:
    lines = (
        "mongodump -p x " * 6000,
        "docker login docker run -p 80:80 " * 4000,
        "sh -c 'mysqldump \"" * 5000,
        "`mysqldump " * 8000,
        '"mysql", ' * 8000,
        "'" + "\\'" * 20000 + " mysql",
        "Authorization: Bearer " + "\\" * 50000,
    )
    started = time.monotonic()
    sizes = [len(redact_secrets(line)) for line in lines]
    assert time.monotonic() - started < 10
    assert sizes
    assert all(size > 0 for size in sizes)
