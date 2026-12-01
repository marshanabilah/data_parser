from dashboard_env import load_dashboard_env


def test_env_loads_dashboard_values_and_respects_existing_environment(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text("ADMIN_PASSWORD_HASH='saved hash'\nDASHBOARD_SECRET=file-secret\nOPENROUTER_API_KEY='key # value'\nOTHER_SETTING=ignored\n")
    monkeypatch.delenv('ADMIN_PASSWORD_HASH', raising=False)
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    monkeypatch.setenv('DASHBOARD_SECRET', 'existing-secret')
    monkeypatch.delenv('OTHER_SETTING', raising=False)
    load_dashboard_env(path)
    import os
    assert os.environ['ADMIN_PASSWORD_HASH'] == 'saved hash'
    assert os.environ['OPENROUTER_API_KEY'] == 'key # value'
    assert os.environ['DASHBOARD_SECRET'] == 'existing-secret'
    assert 'OTHER_SETTING' not in os.environ
