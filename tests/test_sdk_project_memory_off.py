def test_specprofile_forces_project_memory_off():
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    prof = SpecProfile(AgentSpec(name="T"))
    assert prof.load_memory_config().project_memory_enabled is False


def test_specprofile_honors_explicit_opt_in():
    from ziro.memory.models import MemoryConfig
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    spec = AgentSpec(name="T", memory=MemoryConfig(project_memory_enabled=True))
    prof = SpecProfile(spec)
    assert prof.load_memory_config().project_memory_enabled is True
