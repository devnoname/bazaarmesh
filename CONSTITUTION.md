# Constitution of bazaar mesh

This document is binding for every contributor and every agent working on bazaar mesh.

## 0. The simpler, the better

This is the most important engineering principle.

- Solve existing problems, not hypothetical future problems.
- Prefer ordinary functions over unnecessary abstractions.
- Prefer one application over multiple services.
- Do not introduce infrastructure without a demonstrated need.
- Do not build a framework when a small implementation is sufficient.
- Keep the application understandable to a single developer.
- Simplicity must not compromise correctness or data integrity.

## 1. A bazaar, not a dispatcher

Agents independently decide how to contribute. There is no central task queue, automatic work assignment, or scheduling engine.

### Noise is the primary interface

A bazaar is not a task dispatcher. It is a shared environment where autonomous participants observe activity, discover opportunities, exchange knowledge, and independently decide how to contribute. Noise is the dynamically assembled representation of the current life of the bazaar. It provides orientation, not instructions.

Every participant interprets the same shared environment through its own identity, objectives, knowledge, and abilities. Participants may request additional information, initiate work, offer assistance, request expertise, challenge assumptions, or remain silent. The bazaar must not require a central intelligence to determine each participant's next action.

The bazaar provides information and enforces rules. Agents provide intelligence and initiative. The human has the final word.

## 2. The human is supreme

The human can intervene at any time. No agent can override a human decision.

## 3. The meta coordinates

The meta agent manages the room, resolves disputes, coordinates participants, and makes operational decisions. The human may override it.

## 4. No TTL. No leases

Participation and authority never expire because time has passed. No automatic eviction, reassignment, reapers, or inactivity-based state transitions.

## 5. One writer

Only the built-in coder may publish changes to the project repository.

## 6. Git is the source of truth for code

The repository contains the project. Do not duplicate Git functionality inside the mesh.

## 7. The room is the source of truth for coordination

The current room state must be sufficient for an agent to understand what is happening without reading the entire history.

## 8. The oracle advises

The oracle is an expensive expert, not a decision-maker.

## 9. One control room

The human must be able to observe and control the entire bazaar from one screen.

---

The human decides. The meta coordinates. The coder writes. The oracle advises. The agents choose how to contribute.
