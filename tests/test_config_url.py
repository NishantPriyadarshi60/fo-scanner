from pydantic import SecretStr

from fo_scanner.config import Settings


def test_sqlalchemy_url_encodes_special_password_chars():
    s = Settings.model_construct(
        dhan_client_id="x",
        dhan_access_token=SecretStr("t"),
        dhan_application_name="test",
        db_host="127.0.0.1",
        db_port=15432,
        db_name="db",
        db_user="user",
        db_password=SecretStr("p@ss/w:rd"),
        db_schema="test",
    )
    url = s.sqlalchemy_url()
    assert url.password == "p@ss/w:rd"
    assert url.host == "127.0.0.1"
    assert url.database == "db"
    rendered = url.render_as_string(hide_password=False)
    assert "p@ss/w:rd" not in rendered or "%40" in rendered or url.password == "p@ss/w:rd"
    # URL.create keeps password structured; string form percent-encodes @
    assert "%40" in url.render_as_string(hide_password=False)
