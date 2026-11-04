# AI_AGENT camera — spec

Status: planned. Module: `rig_studio/ai_bridge/` (localhost MCP socket, port 9876).

## Purpose

Give any AI agent (or human) a reusable measuring camera in the live Blender scene:
screenshots taken by `AI_AGENT` carry absolute scale and coordinates, so an agent
can judge proportions, distances and positions from pixels alone.

## Scene setup (created once, idempotent, get-or-create by name)

| Object | What |
|---|---|
| `AI_AGENT` | camera, 50 mm, child of nothing |
| `AI_AGENT_Target` | empty; camera has a Track-To constraint to it. Agents move the target and set distance — aiming is automatic |
| Rulers | two 10 cm bars (horizontal + vertical), **children of the camera** at a fixed distance in front of the lens: constant apparent size in every frame regardless of camera flight |
| `AI_AGENT_Grid` | ground-plane grid, 0.5 m cells, with text labels for X/Y coordinates at the axes. Hidden by default |

## Visibility profile

When shooting through `AI_AGENT`:

- show `AI_AGENT_Grid` and the rulers;
- hide helper clutter (`cs_*` control shapes, facial landmarks, metarigs);
- restore previous visibility states after the shot.

Ordinary scene cameras and the user's viewport are unaffected.

## API (executed through the bridge socket)

```
ai_agent_camera.fly(x, y, z, look_at=None, distance=None)   # place/aim camera
ai_agent_camera.shoot(path, overlay=True)                   # render/screenshot from AI_AGENT
```

Both are plain bpy functions any agent can call via the existing `execute` socket
protocol (`blender_live.py` runner).

## Constraints

- Socket is localhost-only and unauthenticated — never expose it beyond the machine.
- The camera rig must never be deleted by cleanup passes: get-or-create by exact name.
- Shooting must not disturb the user's viewport (offscreen render or save/restore of the view).
