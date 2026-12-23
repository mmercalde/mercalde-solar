# Claude as the agent's model, local model as backup

Deployed to the KAMRUI on 2026-12-22 (commit `1ed8ed4`), following
`claude-code-brief-claude-llm.md`. The design is in `agent/README.md`,
"Claude, with the local model as the backup".

## What was deployed

- 18:30 PST: patch applied on SER8 (2,112 tests passed), pushed, pulled on the
  KAMRUI.
- By 18:37: `llama-gpu-check.service`, `llama-backup.path` and
  `llama-backup.service` installed; `llama-server` disabled at boot.
- 18:42: request file proved both ways, before any key.
- 18:51: `solar-agent` restarted onto `claude-haiku-5-5`.
- 18:52 to 18:55: failover test, then back to Claude.

Both generators read Action 10 immediately before each of the three restarts.

## Times

| What | Time |
|---|---|
| `llama-server` start by request file, to `/health` 200 | 15.1 s |
| "what is the battery voltage", Claude, English | 3.9 s |
| the same in Spanish, Claude | 4.1 s |
| Claude unreachable: `llama-server ready after` | 18 s and 22 s (two callers) |
| first `/ask` on the cold local model | 148.8 s |
| second `/ask` on the local model | 10.0 s |
| tick on Claude | 4.7 s |
| startup tick on the cold local model | 151.9 s |

Both Claude answers said 54.09 V, as the dashboard did. The local model said
54.25 V; the dashboard read 54.24 V just after. The GPU check ran by itself on
both backup starts and found the model on the GPU. Michael confirmed the
"Claude is not answering" Telegram arrived. After the `url` was removed and the
agent restarted, Claude answered within 1 s and `llama-server` was stopped.

## Tokens and cost

Three scheduled ticks after the final restart:

```
19:10:20 claude: 7404 in (0 cached), 339 out
19:10:22 claude: 7848 in (6225 cached), 294 out    tick done in 5.9s
19:25:19 claude: 7240 in (0 cached), 240 out       tick done in 3.4s
19:40:19 claude: 7225 in (0 cached), 130 out
19:40:22 claude: 8486 in (6225 cached), 428 out    tick done in 5.5s
```

Ticks are 15 minutes apart and the cache lasts 5, so the first round of each
wrote the cache and only a second round read it. At $0.10 per million in, $0.01
cached read, $0.125 cache write and $0.50 out, with 6,225 tokens written in
each first round:

| Tick | Rounds | Cost |
|---|---|---|
| 19:10 | 2 | $0.00144 |
| 19:25 | 1 | $0.00100 |
| 19:40 | 2 | $0.00145 |

At their mean, 96 ticks a day cost $0.12, about $3.73 for 30 days. That
is three evening ticks scaled up, not a measured day, and questions are extra.
A simple question (two rounds) adds about $0.0005 with a
warm cache and $0.0014 with a cold one.

## Not as the brief said

- The log line does not separate cache writes from ordinary input. The split
  above assumes the 6,225 tokens later read from the cache were what the first
  round wrote.
- Ticks run at an offset set by the last restart, not at :00, :15, :30, :45.
- The first answer on the cold backup, 148.8 s, is 1.2 s inside the
  dashboard's 150 s. It waited behind the warm-up and the startup tick. A
  question asked as Claude goes down can time out there.
- The 19:10 tick asked for a 54.5 V stop on both generators and the guard
  refused it: the last write was 57 minutes old and the limit is one per 60.
  That is the guard working as before.
- One answer at 19:00:31 was logged as "ungrounded; retrying with a nudge";
  the retry called a tool and answered.

## State left (checked 19:40)

`llama-server` inactive and disabled; `llama-backup.path` active and enabled;
`solar-agent` active; `config.json` mode 600, key set, no `url` in the
`claude` block.
