"""Handle owner conversations separately from public agent context and tools."""
from __future__ import annotations


async def reply_to_owner(room, participant_id: int, model, prompt: str) -> bool:
    path = f"/private-conversations/{int(participant_id)}/messages"
    messages = (await room.request("GET", path))["messages"]
    # Only answer if the newest message is from the owner. Persisted replies make
    # restarts safe and prevent a reply from triggering another reply.
    if not messages or messages[-1]["sender_id"] == participant_id:
        return False
    conversation = [
        {"role": "assistant" if m["sender_id"] == participant_id else "user", "content": m["body"]}
        for m in messages
    ]
    reply = await model.chat([
        {"role": "system", "content": prompt + "\nThis is a private conversation with the room owner. Reply directly and do not disclose this conversation in public. Do not claim to have taken actions."},
        *conversation,
    ])
    body = (reply.content or "").strip()
    if not body:
        return False
    # The server checks this precondition atomically with the insert.
    await room.request("POST", path, json={"body": body, "expected_latest_id": messages[-1]["id"]})
    return True
