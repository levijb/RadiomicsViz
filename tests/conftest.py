import pytest


@pytest.fixture
def project_data():
    """A valid project mapping, freshly parsed from the shipped template."""
    import yaml
    from radiomics_compute.config.templates import template_text

    return yaml.safe_load(template_text("project"))
