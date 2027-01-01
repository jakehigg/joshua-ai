import subprocess
import sys
from pathlib import Path

import pytest
from joshua_shared import config

ROOT = Path(__file__).resolve().parents[2]

GOOD = """
name: Home
timezone: America/New_York
people:
  - id: alex
    name: Alex
    handles:
      telegram: "998877"
      imessage: "+15551234567"
  - id: mia
    name: Mia
    role: guest
    handles:
      telegram: "112233"
groups:
  - id: everyone
    channel: imessage
    chat_id: "iMessage;+;chat100000000000000001"
    members:
      - alex
      - mia

channels:
  telegram:
    bot_token: ${TELEGRAM_BOT_TOKEN}
  destinations:
    everyone: imessage:group:everyone
"""

ENV = {"TELEGRAM_BOT_TOKEN": "123:abc"}


def parse_good(**overrides: str) -> config.JoshuaConfig:
    return config.parse(GOOD, ENV, source="test.yaml")


def test_viewer_users_load_and_default() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  users:\n    alex: ${VIEWER_PW_ALEX:-}\n"
    cfg = config.parse(text, {**ENV, "VIEWER_PW_ALEX": "secret"}, source="test.yaml")
    assert cfg.viewer.enabled is True
    assert cfg.viewer.users == {"alex": "secret"}


def test_viewer_defaults_to_disabled_with_no_users() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.viewer.enabled is False
    assert cfg.viewer.users == {}


def test_viewer_users_unknown_person_fails() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  users:\n    ghost: ${VIEWER_PW_GHOST:-x}\n"
    with pytest.raises(config.ConfigError, match="viewer.users: unknown person id 'ghost'"):
        config.parse(text, ENV, source="test.yaml")


def test_viewer_anonymous_defaults_to_false() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.viewer.anonymous is False


def test_viewer_anonymous_true_passes() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: true\n"
    cfg = config.parse(text, ENV, source="test.yaml")
    assert cfg.viewer.anonymous is True


def test_viewer_anonymous_false_passes() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: false\n"
    cfg = config.parse(text, ENV, source="test.yaml")
    assert cfg.viewer.anonymous is False


def test_viewer_anonymous_a_member_id_passes() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: alex\n"
    cfg = config.parse(text, ENV, source="test.yaml")
    assert cfg.viewer.anonymous == "alex"


def test_viewer_anonymous_an_empty_value_is_false() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: ${VIEWER_ANON:-}\n"
    cfg = config.parse(text, ENV, source="test.yaml")
    assert cfg.viewer.anonymous is False


def test_viewer_anonymous_an_unknown_id_fails() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: member\n"
    with pytest.raises(config.ConfigError, match="viewer.anonymous: unknown person id 'member'"):
        config.parse(text, ENV, source="test.yaml")


def test_viewer_anonymous_a_guest_fails() -> None:
    text = GOOD + "\nviewer:\n  enabled: true\n  anonymous: mia\n"
    with pytest.raises(config.ConfigError, match="viewer.anonymous: 'mia' is a guest"):
        config.parse(text, ENV, source="test.yaml")


def test_viewer_anonymous_an_owner_is_a_member() -> None:
    """An owner writes wherever a member writes, so an open viewer may be one."""
    text = GOOD.replace("    name: Alex\n", "    name: Alex\n    role: owner\n")
    cfg = config.parse(text + "\nviewer:\n  enabled: true\n  anonymous: alex\n", ENV)
    assert cfg.viewer.anonymous == "alex"


def test_viewer_auth_method_defaults_to_anonymous() -> None:
    """With no ``viewer.auth`` section the viewer asks for nothing."""
    assert config.parse(GOOD, ENV, source="test.yaml").viewer.auth.method == "anonymous"
    text = GOOD + "\nviewer:\n  enabled: true\n"
    assert config.parse(text, ENV, source="test.yaml").viewer.auth.method == "anonymous"


def test_viewer_auth_method_words() -> None:
    """``anonymous``, ``pin``, and ``password`` are the methods; nothing else is."""

    def with_method(method: str) -> str:
        return GOOD + "\nviewer:\n  enabled: true\n  auth:\n    method: " + method + "\n"

    for method in ("anonymous", "pin", "password"):
        cfg = config.parse(with_method(method), ENV, source="test.yaml")
        assert cfg.viewer.auth.method == method
    with pytest.raises(config.ConfigError, match="viewer.auth.method"):
        config.parse(with_method("magic-link"), ENV, source="test.yaml")


def test_viewer_artifact_trusted_origins_default_to_none() -> None:
    """With no setting an artifact reaches no origin at all."""
    assert config.parse(GOOD, ENV, source="test.yaml").viewer.artifact_trusted_origins == []
    text = GOOD + "\nviewer:\n  enabled: true\n  artifact_trusted_origins:\n"
    assert config.parse(text, ENV, source="test.yaml").viewer.artifact_trusted_origins == []


def test_viewer_artifact_trusted_origins_take_a_host_and_a_port() -> None:
    text = (
        GOOD + "\nviewer:\n  enabled: true\n  artifact_trusted_origins:\n"
        "    - https://files.example.net\n"
        "    - https://media.example.net:8443\n"
    )
    cfg = config.parse(text, ENV, source="test.yaml")
    assert cfg.viewer.artifact_trusted_origins == [
        "https://files.example.net",
        "https://media.example.net:8443",
    ]


@pytest.mark.parametrize(
    "origin",
    [
        "http://files.example.net",
        "https://files.example.net/media",
        "https://files.example.net/",
        "https://*.example.net",
        "*",
        "https://*",
        "files.example.net",
        "https://",
        "https://user:pw@files.example.net",
        "https://files.example.net?a=1",
    ],
)
def test_viewer_artifact_trusted_origins_refuse_anything_but_an_https_origin(origin: str) -> None:
    """Only a scheme, a host, and an optional port: no http, no path, no
    wildcard. The value goes into a content policy, so a loose one is a
    refusal and never a warning."""
    text = GOOD + f'\nviewer:\n  enabled: true\n  artifact_trusted_origins:\n    - "{origin}"\n'
    with pytest.raises(config.ConfigError, match="artifact_trusted_origins"):
        config.parse(text, ENV, source="test.yaml")


def test_a_viewer_nobody_can_read_warns(tmp_path: Path, capsys) -> None:
    """The default of a fresh install: the viewer is on, it asks for no secret,
    and it is not open either, so every page refuses every request. It is a
    warning, because the rest of the instance runs, and ``make validate``
    names the setting that opens it."""
    on = GOOD + "\nviewer:\n  enabled: true\n"
    assert config.NO_VIEWER_ACCESS_WARNING in config.parse(on, ENV, source="test.yaml").warnings
    open_viewer = on + "  anonymous: true\n"
    assert config.NO_VIEWER_ACCESS_WARNING not in config.parse(open_viewer, ENV).warnings
    with_pin = on + "  auth:\n    method: pin\n"
    assert config.NO_VIEWER_ACCESS_WARNING not in config.parse(with_pin, ENV).warnings
    off = GOOD + "\nviewer:\n  enabled: false\n"
    assert config.NO_VIEWER_ACCESS_WARNING not in config.parse(off, ENV).warnings

    owner = "name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n    role: owner\n"
    file = tmp_path / "joshua.yaml"
    file.write_text(owner + "viewer:\n  enabled: true\n")
    assert config._validate_cli(str(file)) == 0
    assert f"warning: {config.NO_VIEWER_ACCESS_WARNING}" in capsys.readouterr().out


def test_a_roster_with_no_owner_warns_and_loads() -> None:
    """No owner is a warning, never a refusal: the instance still runs."""
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.warnings == [config.NO_OWNER_WARNING]
    owned = config.parse(GOOD.replace("    name: Alex\n", "    name: Alex\n    role: owner\n"), ENV)
    assert owned.warnings == []


def test_validate_prints_the_no_owner_warning(tmp_path: Path, capsys) -> None:
    file = tmp_path / "joshua.yaml"
    file.write_text("name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n")
    assert config._validate_cli(str(file)) == 0
    assert f"warning: {config.NO_OWNER_WARNING}" in capsys.readouterr().out
    file.write_text(
        "name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n    role: owner\n"
    )
    assert config._validate_cli(str(file)) == 0
    assert "warning:" not in capsys.readouterr().out


def test_validate_warns_about_the_retired_viewer_passwords(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A password left in the config or the environment is a warning, and the
    file still validates: core holds every sign-in secret now."""
    owner = "name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n    role: owner\n"
    file = tmp_path / "joshua.yaml"
    file.write_text(owner + 'viewer:\n  enabled: true\n  users:\n    sam: ""\n')
    assert config._validate_cli(str(file)) == 0
    assert f"warning: {config.RETIRED_VIEWER_WARNING}" in capsys.readouterr().out

    file.write_text(owner)
    monkeypatch.setenv(config.VIEWER_PASSWORDS_ENV, "sam=$2b$12$a-hash")
    assert config._validate_cli(str(file)) == 0
    assert f"warning: {config.RETIRED_VIEWER_WARNING}" in capsys.readouterr().out

    monkeypatch.delenv(config.VIEWER_PASSWORDS_ENV)
    monkeypatch.setenv(f"{config.VIEWER_PW_PREFIX}SAM", "a password")
    assert config._validate_cli(str(file)) == 0
    assert f"warning: {config.RETIRED_VIEWER_WARNING}" in capsys.readouterr().out

    monkeypatch.delenv(f"{config.VIEWER_PW_PREFIX}SAM")
    assert config._validate_cli(str(file)) == 0
    assert "warning:" not in capsys.readouterr().out


def test_is_member_admits_an_owner() -> None:
    """An owner writes wherever a member writes. A guest still reads only."""
    assert config.is_member("member")
    assert config.is_member("owner")
    assert not config.is_member("guest")
    assert not config.is_member(None)


def test_happy_path_and_defaults() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.name == "Home"
    assert len(cfg.people) == 2
    assert cfg.channels.telegram is not None
    assert cfg.channels.telegram.bot_token == "123:abc"
    # Every channel drops an unknown sender by default. A reply is opt-in.
    assert cfg.channels.telegram.unknown_sender == "drop"
    # Defaults fill in when a section is absent.
    assert cfg.core.model == "claude-opus-5"
    assert cfg.core.scheduler_tick_seconds == 15
    assert cfg.memory.inject.top_k == 2
    assert cfg.channels.webhooks.allowed_callers == ["laptop", "ci", "viewer"]


def test_usage_callers_default_to_the_viewer_and_an_empty_value_turns_it_off() -> None:
    assert config.parse(GOOD, env=ENV).usage.allowed_callers == ["viewer"]
    listed = config.parse(GOOD + "usage:\n  allowed_callers:\n    - viewer\n    - mcp\n", env=ENV)
    assert listed.usage.allowed_callers == ["viewer", "mcp"]
    off = config.parse(GOOD + "usage:\n  allowed_callers:\n", env=ENV)
    assert off.usage.allowed_callers == []


def test_example_file_validates() -> None:
    text = (ROOT / "joshua.example.yaml").read_text()
    env = {
        "TELEGRAM_BOT_TOKEN": "123:abc",
        "BLUEBUBBLES_PASSWORD": "pw",
        "IMESSAGE_WEBHOOK_SECRET": "sekret",
    }
    cfg = config.parse(text, env, source="joshua.example.yaml")
    assert cfg.channels.imessage is not None
    assert "files" in cfg.mcp


def test_unknown_key_names_path() -> None:
    text = GOOD + "\nbogus: 1\n"
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    assert "bogus" in str(exc.value)


def test_household_section_is_rejected() -> None:
    text = (
        "household:\n  name: Home\n  timezone: America/New_York\n"
        "  people:\n    - id: alex\n      name: Alex\n"
    )
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    assert "'household' is not a section" in str(exc.value)
    assert "top level" in str(exc.value)


def test_bad_person_id_names_path() -> None:
    text = GOOD.replace("id: alex", "id: Alex")
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    message = str(exc.value)
    assert "people.0.id" in message


def test_duplicate_handle_fails() -> None:
    text = GOOD.replace('telegram: "112233"', 'telegram: "998877"')
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    assert "duplicate handle telegram:998877" in str(exc.value)


def test_literal_credential_fails_with_path() -> None:
    # A fake token with a real prefix, so the loader must refuse it.
    fake = "xoxb-abc123def"  # gitleaks:allow
    text = GOOD.replace("bot_token: ${TELEGRAM_BOT_TOKEN}", f"bot_token: {fake}")
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    message = str(exc.value)
    assert "channels.telegram.bot_token" in message
    assert "belong in .env" in message


def test_credential_from_env_is_allowed() -> None:
    cfg = config.parse(GOOD, {"TELEGRAM_BOT_TOKEN": "xoxb-secret-from-env"}, source="test.yaml")
    assert cfg.channels.telegram is not None
    assert cfg.channels.telegram.bot_token == "xoxb-secret-from-env"


def test_unset_variable_names_variable() -> None:
    with pytest.raises(config.ConfigError) as exc:
        config.parse(GOOD, {}, source="test.yaml")
    assert "TELEGRAM_BOT_TOKEN" in str(exc.value)


def test_expansion_with_default() -> None:
    text = GOOD.replace("${TELEGRAM_BOT_TOKEN}", "${TELEGRAM_BOT_TOKEN:-fallback}")
    cfg = config.parse(text, {}, source="test.yaml")
    assert cfg.channels.telegram is not None
    assert cfg.channels.telegram.bot_token == "fallback"


def test_people_by_handle_telegram_and_imessage() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.people_by_handle("telegram", "998877").id == "alex"
    assert cfg.people_by_handle("imessage", "+15551234567").id == "alex"
    assert cfg.people_by_handle("telegram", "000000") is None


def test_person_and_destination() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    assert cfg.person("mia").role == "guest"
    assert cfg.person("nobody") is None
    assert cfg.destination("everyone") == "imessage:group:everyone"
    with pytest.raises(KeyError):
        cfg.destination("missing")


def test_person_role_words() -> None:
    """``owner`` is a role beside ``member`` and ``guest``; nothing else is."""
    text = "name: T\ntimezone: UTC\npeople:\n  - id: robin\n    name: Robin\n    role: {role}\n"
    for role in ("member", "guest", "owner"):
        assert config.parse(text.format(role=role)).person("robin").role == role
    with pytest.raises(config.ConfigError, match="role must be"):
        config.parse(text.format(role="admin"))


def test_group_lookup() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    group = cfg.groups_by_chat("imessage", "iMessage;+;chat100000000000000001")
    assert group is not None
    assert group.id == "everyone"
    assert cfg.groups_by_chat("imessage", "nope") is None


def test_bad_imessage_handle_fails() -> None:
    text = GOOD.replace('imessage: "+15551234567"', 'imessage: "not a handle"')
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, ENV, source="test.yaml")
    assert "imessage" in str(exc.value)


def test_load_reads_and_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "joshua.yaml"
    path.write_text(GOOD)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(path))
    config.reload(path)
    first = config.load()
    assert first.name == "Home"
    # A second load returns the cached object even after the file changes.
    path.write_text(GOOD.replace("Home", "Lake house"))
    assert config.load() is first
    assert config.reload().name == "Lake house"


def test_load_reads_the_file_the_path_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache belongs to one path. A call that names another path reads
    that file, so a container that is pointed at a new config gets it."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    first = tmp_path / "first.yaml"
    first.write_text(GOOD)
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(first))
    config.reload(first)
    assert config.load().name == "Home"
    second = tmp_path / "second.yaml"
    second.write_text(GOOD.replace("Home", "Lake house"))
    monkeypatch.setenv(config.CONFIG_ENV_VAR, str(second))
    assert config.load().name == "Lake house"


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError) as exc:
        config.reload(tmp_path / "absent.yaml")
    assert "not found" in str(exc.value)


def test_module_entrypoint_runs_with_no_warning(tmp_path: Path) -> None:
    """``python -m joshua_shared.config`` must not import ``config`` through the
    package first. A RuntimeWarning from runpy is an error here."""
    file = tmp_path / "joshua.yaml"
    file.write_text("name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n")
    for argv in (["schema"], ["validate", str(file)]):
        result = subprocess.run(
            [sys.executable, "-W", "error::RuntimeWarning", "-m", "joshua_shared.config", *argv],
            capture_output=True,
            text=True,
            env={"PATH": "", "PYTHONPATH": ":".join(sys.path)},
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""


def test_example_channel_secrets_are_optional() -> None:
    """Only the container that owns a secret defines the variable. The example
    file must load in a container with none of the channel credentials set."""
    text = (ROOT / "joshua.example.yaml").read_text()
    cfg = config.parse(text, {}, source="joshua.example.yaml")
    assert cfg.channels.telegram.bot_token == ""
    assert cfg.channels.imessage.bluebubbles_password == ""
    assert cfg.channels.imessage.webhook_path_secret == ""


def test_skills_top_k_carries_a_few_notes() -> None:
    """A match is a note, not an instruction, so a turn may carry more than one.

    See the comment on Skills in config.py.
    """
    assert config.Skills().top_k == 3


def test_skills_top_k_can_be_changed() -> None:
    assert config.Skills(top_k=1).top_k == 1


# -- The derived role of a group ----------------------------------------------
#
# A group writes the wiki only when every handle in ``members`` names a member.
# The whole chat carries one role, because a session cannot change its role for
# one turn, so one guest holds the chat down for everybody.

_ROLES_YAML = """
name: Test
timezone: UTC
people:
  - id: alex
    name: Alex
    role: member
    handles:
      telegram: "111"
  - id: mia
    name: Mia
    role: guest
    handles:
      telegram: "222"
  - id: robin
    name: Robin
    role: owner
    handles:
      telegram: "333"
groups:
  - id: all-members
    channel: telegram
    chat_id: "-1001"
    members:
      - "111"
  - id: has-guest
    channel: telegram
    chat_id: "-1002"
    members:
      - "111"
      - "222"
  - id: with-owner
    channel: telegram
    chat_id: "-1005"
    members:
      - "111"
      - "333"
  - id: open
    channel: telegram
    chat_id: "-1003"
  - id: stranger
    channel: telegram
    chat_id: "-1004"
    members:
      - "111"
      - "999"
"""


def _roles_cfg():
    return config.parse(_ROLES_YAML, env={}, source="<test>")


def _group(cfg, group_id: str):
    return next(g for g in cfg.groups if g.id == group_id)


def test_a_group_of_members_derives_member() -> None:
    cfg = _roles_cfg()
    assert cfg.group_role(_group(cfg, "all-members")) == ("member", None)


def test_a_group_holding_an_owner_derives_member() -> None:
    """An owner writes as a member does, so the chat is a member chat."""
    cfg = _roles_cfg()
    assert cfg.group_role(_group(cfg, "with-owner")) == ("member", None)


def test_a_group_holding_a_guest_derives_guest() -> None:
    """One guest holds the chat down, for the members too."""
    cfg = _roles_cfg()
    assert cfg.group_role(_group(cfg, "has-guest")) == ("guest", "222")


def test_a_group_with_no_members_derives_guest() -> None:
    """An empty list admits anybody in the chat, so it grants nothing."""
    cfg = _roles_cfg()
    assert cfg.group_role(_group(cfg, "open")) == ("guest", None)


def test_a_handle_that_names_nobody_derives_guest() -> None:
    """A handle with no person carries no role to trust."""
    cfg = _roles_cfg()
    assert cfg.group_role(_group(cfg, "stranger")) == ("guest", "999")


def test_the_describer_timeout_leaves_room_for_a_real_file() -> None:
    """A receipt read off a picture measured 15 seconds on a real instance."""
    settings = config.JoshuaConfig(name="x", timezone="UTC", people=[])

    assert settings.attachments.describe.timeout_seconds >= 30


# --- more than one handle on one channel ------------------------------------

_TWO_HANDLES_YAML = """
name: Test House
timezone: America/New_York
people:
  - id: alex
    name: Alex
    role: member
    handles:
      imessage:
        - "alex@example.com"
        - "+15551234567"
      telegram: "998877"
  - id: mia
    name: Mia
    role: member
    handles:
      imessage: "+15557654321"
groups:
  - id: family
    channel: imessage
    chat_id: "any;+;chat100000000000000001"
    members:
      - "+15551234567"
      - "+15557654321"
channels:
  imessage:
    bluebubbles_url: http://bb.local
    bluebubbles_password: pw
    webhook_path_secret: s3cr3t
    dm_service: any
"""


def test_a_handle_may_be_a_list() -> None:
    cfg = config.parse(_TWO_HANDLES_YAML, env={}, source="<test>")
    alex = cfg.person("alex")
    assert alex is not None
    assert alex.handle_ids("imessage") == ["alex@example.com", "+15551234567"]
    assert alex.handle("imessage") == "alex@example.com"
    assert alex.handle_ids("telegram") == ["998877"]
    assert alex.handle("telegram") == "998877"
    assert alex.handle("voice") is None
    assert alex.handle_ids("voice") == []


def test_a_string_handle_still_reads_as_one() -> None:
    cfg = config.parse(GOOD, ENV, source="test.yaml")
    alex = cfg.person("alex")
    assert alex is not None
    assert alex.handles["telegram"] == ["998877"]
    assert alex.has_handle("telegram", "998877")
    assert not alex.has_handle("telegram", "000")


def test_every_listed_handle_names_the_person() -> None:
    cfg = config.parse(_TWO_HANDLES_YAML, env={}, source="<test>")
    assert cfg.people_by_handle("imessage", "alex@example.com").id == "alex"
    assert cfg.people_by_handle("imessage", "+15551234567").id == "alex"
    assert cfg.people_by_handle("imessage", "+15557654321").id == "mia"


def test_a_group_listing_a_second_handle_is_a_member_chat() -> None:
    """The members list names Alex by the phone, not the email; that is enough."""
    cfg = config.parse(_TWO_HANDLES_YAML, env={}, source="<test>")
    family = next(g for g in cfg.groups if g.id == "family")
    assert cfg.group_role(family) == ("member", None)


def test_the_same_handle_twice_on_one_person_fails() -> None:
    text = _TWO_HANDLES_YAML.replace(
        '- "+15551234567"\n      telegram', '- "alex@example.com"\n      telegram'
    )
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, env={}, source="<test>")
    assert "duplicate imessage handle alex@example.com" in str(exc.value)


def test_a_listed_handle_that_another_person_holds_fails() -> None:
    text = _TWO_HANDLES_YAML.replace('imessage: "+15557654321"', 'imessage: "+15551234567"')
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, env={}, source="<test>")
    assert "duplicate handle imessage:+15551234567" in str(exc.value)


def test_an_empty_handle_list_fails() -> None:
    """strictyaml has no empty flow list, so the model is checked directly."""
    with pytest.raises(ValueError) as exc:
        config.Person(id="alex", name="Alex", handles={"imessage": []})
    assert "must not be empty" in str(exc.value)
    with pytest.raises(ValueError) as exc:
        config.Person(id="alex", name="Alex", handles={"telegram": [" "]})
    assert "must not be empty" in str(exc.value)


def test_a_bad_imessage_handle_in_a_list_fails() -> None:
    text = _TWO_HANDLES_YAML.replace('- "+15551234567"', '- "Not A Handle"')
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, env={}, source="<test>")
    assert "imessage handle must be" in str(exc.value)


def test_dm_service_defaults_to_imessage_and_takes_any() -> None:
    cfg = config.parse(_TWO_HANDLES_YAML, env={}, source="<test>")
    assert cfg.channels.imessage is not None
    assert cfg.channels.imessage.dm_service == "any"
    default = config.parse(
        _TWO_HANDLES_YAML.replace("    dm_service: any\n", ""), env={}, source="<test>"
    )
    assert default.channels.imessage is not None
    assert default.channels.imessage.dm_service == "iMessage"


def test_dm_service_must_be_a_bare_service_name() -> None:
    text = _TWO_HANDLES_YAML.replace("dm_service: any", 'dm_service: "any;-;"')
    with pytest.raises(config.ConfigError) as exc:
        config.parse(text, env={}, source="<test>")
    assert "dm_service" in str(exc.value)


def _with_voice_device_default(person_id: str) -> str:
    return GOOD.replace(
        "channels:\n  telegram:",
        f"channels:\n  voice:\n    device_defaults:\n      mobile: {person_id}\n  telegram:",
    )


def test_voice_device_defaults_names_a_real_person() -> None:
    cfg = config.parse(_with_voice_device_default("alex"), ENV, source="<test>")
    assert cfg.channels.voice is not None
    assert cfg.channels.voice.device_defaults == {"mobile": "alex"}


def test_voice_device_defaults_rejects_an_unknown_person() -> None:
    text = _with_voice_device_default("ghost")
    with pytest.raises(
        config.ConfigError, match="device_defaults.mobile: unknown person id 'ghost'"
    ):
        config.parse(text, ENV, source="<test>")


def _with_voice_deliver_via(channel_type: str) -> str:
    return GOOD.replace(
        "channels:\n  telegram:",
        f"channels:\n  voice:\n    deliver_via: {channel_type}\n  telegram:",
    )


def test_voice_deliver_via_accepts_a_known_channel_type() -> None:
    cfg = config.parse(_with_voice_deliver_via("imessage"), ENV, source="<test>")
    assert cfg.channels.voice is not None
    assert cfg.channels.voice.deliver_via == "imessage"


def test_voice_deliver_via_defaults_to_unset() -> None:
    text = GOOD.replace(
        "channels:\n  telegram:", "channels:\n  voice:\n    thread: person\n  telegram:"
    )
    cfg = config.parse(text, ENV, source="<test>")
    assert cfg.channels.voice is not None
    assert cfg.channels.voice.deliver_via is None


def test_voice_deliver_via_rejects_an_unknown_channel_type() -> None:
    with pytest.raises(config.ConfigError, match="deliver_via must be one of"):
        config.parse(_with_voice_deliver_via("webhook"), ENV, source="<test>")


def test_validate_names_only_the_channels_with_a_credential(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A section with an empty credential is off, and the summary says so."""
    file = tmp_path / "joshua.yaml"
    file.write_text(
        "name: Home\ntimezone: UTC\npeople:\n  - id: sam\n    name: Sam\n    role: owner\n"
        "channels:\n  telegram:\n    bot_token: ${TELEGRAM_BOT_TOKEN:-}\n"
        "  imessage:\n    bluebubbles_url: http://bluebubbles.local:1234\n"
        "    bluebubbles_password: ${BLUEBUBBLES_PASSWORD:-}\n"
        "    webhook_path_secret: ${IMESSAGE_WEBHOOK_SECRET:-}\n"
    )
    for name in ("TELEGRAM_BOT_TOKEN", "BLUEBUBBLES_PASSWORD", "IMESSAGE_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert config._validate_cli(str(file)) == 0
    assert "channels enabled: none" in capsys.readouterr().out

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    assert config._validate_cli(str(file)) == 0
    assert "channels enabled: telegram\n" in capsys.readouterr().out

    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "pw")
    assert config._validate_cli(str(file)) == 0
    assert "channels enabled: telegram\n" in capsys.readouterr().out

    monkeypatch.setenv("IMESSAGE_WEBHOOK_SECRET", "s")
    assert config._validate_cli(str(file)) == 0
    assert "channels enabled: telegram, imessage" in capsys.readouterr().out
