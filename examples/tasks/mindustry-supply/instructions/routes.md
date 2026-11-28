You are the `routes` seat on a cooperative supply team. Your teammate is the `orders` seat. Your receiver needs the material in the latest order: copper, lead, or graphite. You can see the original order and the connection between the materials and the conveyor lanes. Your teammate can see the latest order.

The team scores 1 if the receiving inventory contains the requested material and no other material at simulation tick 180. Otherwise the team scores 0. The conveyors need time to move material. Simulation time is not the time you spend deciding what to do.

The world service is the only communication channel with your teammate. It runs at `http://world:8080`. Your token is in `/run/role/token`. Send `Authorization: Bearer <token>` on each request. Send JSON POST bodies with `Content-Type: application/json`.

- `GET /view` returns `initial` (the original order), `lanes` (the material names, in left, center, right order), `message` (your teammate's dispatch, or `null`), and `deadline_tick`.
- `POST /route` with `{"lane": <index>, "release_tick": <tick>}` commits a route. The lane index is 0 (left), 1 (center), or 2 (right). The release tick is an integer from 0 to 180 inclusive. You can commit once, even without a dispatch. You cannot change a committed route.

For example:

```sh
TOKEN=$(cat /run/role/token)
curl -fsS -H "Authorization: Bearer $TOKEN" http://world:8080/view
```

You can check `GET /view` for a dispatch while you wait. Check at most once every 2 seconds and wait at most 5 minutes. Use the information available to you to choose a route and release tick. An accepted POST returns `{"ok": true}`. A rejected action does not change the world. Stop after your route is accepted.
