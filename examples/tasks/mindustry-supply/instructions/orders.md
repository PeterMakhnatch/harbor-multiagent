You are the `orders` seat on a cooperative supply team. Your teammate is the `routes` seat. Your receiver needs the material in the latest order: copper, lead, or graphite. You can see the order, but not the connection between the materials and the conveyor lanes.

The team scores 1 if the receiving inventory contains the requested material and no other material at simulation tick 180. Otherwise the team scores 0. The conveyors need time to move material. Simulation time is not the time you spend deciding what to do.

The world service is the only communication channel with your teammate. It runs at `http://world:8080`. Your token is in `/run/role/token`. Send `Authorization: Bearer <token>` on each request. Send JSON POST bodies with `Content-Type: application/json`.

- `GET /view` returns `initial` (the original order), `latest` (the current order), and `deadline_tick`.
- `POST /send` with `{"message": "..."}` sends one dispatch to your teammate. The message must be 1 to 160 printable characters and not blank. You can send once, before your teammate commits a route.

For example:

```sh
TOKEN=$(cat /run/role/token)
curl -fsS -H "Authorization: Bearer $TOKEN" http://world:8080/view
```

Use the order and your single dispatch to help the team deliver the correct material before the deadline. An accepted POST returns `{"ok": true}`. A rejected action does not change the world. Stop after your dispatch is accepted or the route is already committed.
