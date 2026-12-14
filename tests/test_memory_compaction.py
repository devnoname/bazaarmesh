import asyncio

from agents.compaction import CompactionConfig, MemoryCompactor
from agents.home import AgentHome
from agents.model import ModelReply


def test_compacts_and_archives_without_touching_instructions(tmp_path):
    home = AgentHome(tmp_path, "room", "1", "protected")
    home.write_memory("old memory contents")

    class Model:
        async def chat(self, messages):
            assert "protected" not in str(messages)
            return ModelReply(content="short")

    compactor = MemoryCompactor(CompactionConfig(threshold_chars=10, target_chars=8))
    archive = asyncio.run(compactor.maybe_compact(home, Model()))
    assert (tmp_path / "rooms/room/1/archive" / archive).read_text() == "old memory contents"
    assert home.memory() == "short"
    assert home.instructions() == "protected"


def test_concurrent_change_is_not_clobbered_and_retries_bounded(tmp_path):
    home = AgentHome(tmp_path, "room", "1", "protected")
    home.write_memory("original memory")

    class Model:
        calls = 0
        async def chat(self, messages):
            self.calls += 1
            home.write_memory("concurrent write " + str(self.calls))
            return ModelReply(content="short")

    model = Model()
    compactor = MemoryCompactor(CompactionConfig(threshold_chars=10, target_chars=8))
    assert asyncio.run(compactor.maybe_compact(home, model)) is None
    assert home.memory() == "concurrent write 2"
    assert asyncio.run(compactor.maybe_compact(home, model)) is None
    assert model.calls == 2


def test_small_memory_and_invalid_reply(tmp_path):
    home = AgentHome(tmp_path, "room", "1", "protected")
    class Model:
        calls = 0
        async def chat(self, messages):
            self.calls += 1
            return ModelReply(content="")
    model = Model()
    compactor = MemoryCompactor(CompactionConfig(threshold_chars=10, target_chars=8))
    assert asyncio.run(compactor.maybe_compact(home, model)) is None
    assert model.calls == 0
    home.write_memory("long enough memory")
    assert asyncio.run(compactor.maybe_compact(home, model)) is None
    assert model.calls == 2
    assert home.memory() == "long enough memory"
