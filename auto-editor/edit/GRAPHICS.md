<!-- From Tyler's Edit Desk kit, skills/reel-edit/SKILL.md. The runner gives this to Claude when it writes an edit. -->
## The graphics: 17 types, three ways to show each
**`mode`** decides where a graphic lives:
| mode | What the viewer sees | Use it |
|---|---|---|
| `over` | a flat card or pills on the footage, below the captions; the speaker never leaves | **most of the time** |
| `panel` | a paper panel slides up over the bottom third; the speaker keeps talking above it | the key number or list |
| `full` | a full-screen paper cut-away with a circle wipe | once or twice per edit, for the biggest ideas |

| The speaker… | type | fields besides `type`, `word`, `dur` |
|---|---|---|
| says a number | `stat` (counts up, bar if it's a %) | `value`, `prefix`, `suffix`, `label`, `icon`, `tone` |
| says "3 in 5", "nobody", "most people" | `people` | `n`, `of`, `text` |
| names two to four things | `chips` (labeled pills) or `count` (big icons) | `items: [[icon, label, word]]` |
| gives steps, symptoms or complaints | `list` (rows tick on their words) | `text`, `items: [[label, word]]`, `mark`: check/cross |
| corrects a myth, or says "not X" | `strike` | `wrong`, `right` (optional), `hit_word`, `right_word` |
| compares two choices | `versus` (✕ / ✓) | `left`, `right` |
| compares amounts | `compare` (racing bars) | `text`, `items: [[label, value, word]]`, `unit` |
| says up, down, more, less | `trend` (line chart) | `dir`: up/down, `big`, `text` |
| talks about energy, capacity, running low | `meter` (bar) or `level` (battery) | `from`, `to`, `icon`, `text`, `show: true` prints the % |
| talks about days, weeks, stages | `timeline` | `items: [[label, word]]`, `icon` |
| cites a study, or asks a question | `note` | `kicker`, `text`, `icon` |
| lands one punchy phrase | `word` | `text` |
| is introduced | `name` (name tag) | `name`, `role` |
| states the topic | `hero` (icon, ring, two satellites) | `icon`, `also: [icon, icon]`, `text` |
| shows a place, person or product | `photo` placeholder | `label` |

- A `word` inside `items` is the spoken word that item pops on. `tone: "bad"` uses the brand's warning color. `pos: "top"` moves an overlay above the head if there's room.
- Titles: `text` is the title line on full cut-aways; use `title` on a panel.
- **Icons:** moon heart bolt check cross plus dumbbell clock drop sun person people brain doc chart up down lock warn question money building pill calendar search chat fire target phone food shield sad smile.

### Make it lively (QA checks the first four)
- **Something new about every 3–5 s.** A 45 s edit has roughly 10–14 graphics. Never leave the screen bare for more than 7 s.
- **Mostly `over`.** No more than a third of the graphics are `full` cut-aways.
- **Never the same type twice in a row**, and at least five different types in a full-length edit.
- Each graphic stays 3.5 s or less.
- Walk the transcript line by line and ask what each line *is* (a number, a list, a myth, a comparison…), then use the table. Don't default to icons.
- **Only show numbers and claims the speaker actually said.** `trend` and `compare` draw shapes, so use them only when the words support them.
