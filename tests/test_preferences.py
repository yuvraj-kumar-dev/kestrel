import pytest
import yaml

from jobpilot.config import MASTER_TEMPLATE, ProfileError, init_workspace, load_workspace
from jobpilot.models import Preferences


def test_every_template_key_is_a_real_field():
    template = yaml.safe_load(MASTER_TEMPLATE)["preferences"]
    assert set(template) <= set(Preferences.model_fields)
    assert set(template) == set(Preferences.model_fields), "template should document every field"
    Preferences(**{k: v for k, v in template.items() if v is not None})


def _ws_with_prefs(tmp_path, prefs: dict):
    init_workspace(tmp_path)
    ws = load_workspace(tmp_path)
    profile = yaml.safe_load(ws.profile_path.read_text(encoding="utf-8"))
    profile["preferences"] = prefs
    ws.profile_path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    return ws


def test_typo_fails_loudly_naming_the_key(tmp_path):
    ws = _ws_with_prefs(tmp_path, {"salary_flor": 150000, "title_include": ["data"]})
    with pytest.raises(ProfileError, match="unknown key 'salary_flor'"):
        ws.preferences()


def test_bad_value_names_the_key(tmp_path):
    ws = _ws_with_prefs(tmp_path, {"seniority_min": "medior"})
    with pytest.raises(ProfileError, match="'seniority_min'"):
        ws.preferences()


def test_values_are_normalized(tmp_path):
    ws = _ws_with_prefs(tmp_path, {"home_country": "us", "remote_regions": ["us", "eu"], "salary_floor": 150000})
    p = ws.preferences()
    assert (p.home_country, p.remote_regions, p.salary_floor) == ("US", ["US", "EU"], 150000)
