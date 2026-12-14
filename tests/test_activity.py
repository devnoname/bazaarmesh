from bazaar_mesh.activity import ActivityBuffer


def test_activity_is_bounded_isolated_and_cursor_based():
    buffer = ActivityBuffer(room_limit=2, per_room=2)
    buffer.publish("a", "1", "read_file", "started")
    first = buffer.read("a")["activities"][0]["seq"]
    buffer.publish("a", "1", "read_file", "finished")
    buffer.publish("a", "2", "say", "started")
    assert len(buffer.read("a")["activities"]) == 2
    assert len(buffer.read("a", first)["activities"]) == 2
    assert buffer.read("b")["activities"] == []
    buffer.publish("b", "3", "say", "finished")
    buffer.publish("c", "4", "say", "started")
    assert buffer.read("a")["activities"] == []
    assert buffer.read("b")["activities"][0]["actor"] == "3"


def test_read_returns_copies():
    buffer = ActivityBuffer()
    buffer.publish("room", "1", "say", "started")
    buffer.read("room")["activities"][0]["phase"] = "changed"
    assert buffer.read("room")["activities"][0]["phase"] == "started"
