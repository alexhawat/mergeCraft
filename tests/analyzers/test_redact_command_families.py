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
    assert all(size > 0 for size in sizes)


# Cases that wait for the implementation
_PENDING = frozenset(
    {
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-aaaaaaaaaaaaaaaaaaaaaaaa-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-aaaaaaaaaaaaaaaaaaaaaaaa-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-abc-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-abc-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-canarypw1-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-canarypw1-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-password-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-password-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[assignment-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[curl-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-aaaaaaaaaaaaaaaaaaaaaaaa-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-aaaaaaaaaaaaaaaaaaaaaaaa-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-abc-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-abc-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-canarypw1-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-canarypw1-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-password-Basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-password-basic]",
        "test_authorization_value_is_redacted_whatever_its_shape[escaped-json-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[header-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[json-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[no-space-password-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-abc-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-abc-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-canarypw1-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-canarypw1-bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-password-Bearer]",
        "test_authorization_value_is_redacted_whatever_its_shape[proxy-password-bearer]",
        "test_only_the_password_is_replaced",
        'test_password_argument_is_redacted[ENTRYPOINT ["sh", "-c", "mongodump -p canarypw1"]]',
        "test_password_argument_is_redacted[Run `mysqldump -pcanarypw1` first]",
        'test_password_argument_is_redacted[["docker","login","-p","canarypw1"]]',
        'test_password_argument_is_redacted[["mysql","-pcanarypw1"]]',
        "test_password_argument_is_redacted[buildah login -p canarypw1 x]",
        "test_password_argument_is_redacted[buildah login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[buildah login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[crane auth login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[crane auth login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[curl -H 'Authorization: Bearer canarypw1']",
        "test_password_argument_is_redacted[docker login -u docker -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[don't run mysqldump -pcanarypw1 here]",
        "test_password_argument_is_redacted[echo canarypw1 | buildah login -u ci --password-stdin registry.example.test]",
        "test_password_argument_is_redacted[kubectl exec db -- sh -c 'buildah login -p canarypw1 x']",
        "test_password_argument_is_redacted[mariadb-admin -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mariadb-backup -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mariadb-dump -pcanarypw1 d]",
        "test_password_argument_is_redacted[mariadb-dump -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mongo -u root -p canarypw1 --db app]",
        "test_password_argument_is_redacted[mongo -u root -pcanarypw1 --db app]",
        "test_password_argument_is_redacted[mongodump -p canarypw1 --out mongo-backup]",
        "test_password_argument_is_redacted[mongodump -p canarypw1]",
        "test_password_argument_is_redacted[mongodump -u root -p canarypw1 --db app]",
        "test_password_argument_is_redacted[mongodump -u root -pcanarypw1 --db app]",
        "test_password_argument_is_redacted[mongoexport -u root -p canarypw1 --db app]",
        "test_password_argument_is_redacted[mongoexport -u root -pcanarypw1 --db app]",
        "test_password_argument_is_redacted[mongoimport -u root -p canarypw1 --db app]",
        "test_password_argument_is_redacted[mongoimport -u root -pcanarypw1 --db app]",
        "test_password_argument_is_redacted[mongorestore -u root -p canarypw1 --db app]",
        "test_password_argument_is_redacted[mongorestore -u root -pcanarypw1 --db app]",
        "test_password_argument_is_redacted[mysql.exe -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysql_upgrade -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysqladmin -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysqladmin -u root -pcanarypw1 ping]",
        "test_password_argument_is_redacted[mysqlcheck -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysqldump -u root -pcanarypw1 mysql]",
        "test_password_argument_is_redacted[mysqldump-8.4 -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysqlimport -pcanarypw1 d f]",
        "test_password_argument_is_redacted[mysqlimport -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[mysqlshow -u root -pcanarypw1 db]",
        "test_password_argument_is_redacted[nerdctl login --password-stdin registry.example.test <<< canarypw1]",
        "test_password_argument_is_redacted[nerdctl login -p canarypw1]",
        "test_password_argument_is_redacted[nerdctl login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[nerdctl login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[oc login -p canarypw1]",
        "test_password_argument_is_redacted[oc login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[oc login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[oras login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[oras login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[redis-cli --pass canarypw1 ping]",
        "test_password_argument_is_redacted[run(['mysqladmin', '-u', 'root', '-pcanarypw1'])]",
        'test_password_argument_is_redacted[sh -c "mysqldump -pcanarypw1 db"]',
        "test_password_argument_is_redacted[skopeo login -p canarypw1 x]",
        "test_password_argument_is_redacted[skopeo login -u ci -p canarypw1 registry.example.test]",
        "test_password_argument_is_redacted[skopeo login -u ci -pcanarypw1 registry.example.test]",
        "test_password_argument_is_redacted[ssh mongo1 mongodump -p 12345678]",
        "test_password_argument_is_redacted[ssh mongo1 mongodump -p canarypw1]",
        'test_password_argument_is_redacted[subprocess.run(["curl","-su","admin:canarypw1"])]',
        'test_password_argument_is_redacted[subprocess.run(["skopeo", "login", "-p", "canarypw1"])]',
    }
)


@pytest.fixture(autouse=True)
def _mark_pending(request: pytest.FixtureRequest) -> None:
    if request.node.name in _PENDING:
        request.node.add_marker(pytest.mark.xfail(reason="green after W3", strict=True))


# End of the waiting cases
