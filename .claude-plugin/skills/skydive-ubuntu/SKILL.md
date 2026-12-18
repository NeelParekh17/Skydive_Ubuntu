---
name: skydive-ubuntu
description: Observe, guide, and safely operate an Ubuntu Linux desktop through the Skydive Ubuntu MCP server (screenshots, AT-SPI2 elements, batched actions, and click-through annotations).
---

# Skydive Ubuntu Desktop Control

Use the `skydive` MCP server tools whenever the user asks you to inspect, point out, or operate GUI applications on Ubuntu Linux.

## Safe Workflow

1. **Observe first**: call `skydive_observe(include_screenshot=True)` (optionally scoped with `private_app`) to inspect the current screenshot and `#N` accessibility elements.
2. **Choose the least-intrusive mode**:
   - Stay in `dry-run` (default) when previewing.
   - Use `guide` + `skydive_annotate` to draw boxes, arrows, or numbered steps on screen without touching mouse/keyboard.
   - Use `background` (`skydive_set_mode("background")`) for `#N` element commands (`press #N`, `type #N "..."`) without moving the user's cursor.
   - Switch to `drive` only when the user explicitly asked you to interact directly with an app that requires pointer/key input.
3. **Minimize round-trips**: group related steps with `skydive_run_batch(..., screenshot_after=True)` or pass `screenshot_after=True` to `skydive_act`.
4. **Respect SafetyGate**: risky actions (`sudo`, deletes, sends, payments, password fields) are denied over MCP because MCP cannot show an interactive user prompt; never attempt to bypass them.
5. **Emergency stop**: call `skydive_stop()` immediately if anything goes wrong.
