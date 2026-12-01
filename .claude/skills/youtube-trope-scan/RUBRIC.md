# Judging rubric

The goal is a list of tropes Fictora can rebuild in a world of its own. A trope is free to reuse. A specific work is not: its names, its magic system, its key scenes and its plot order stay off-limits even with a twist. So every judgment answers three questions about one video. Is it drawn? Is it an original story? What is the engine underneath it?

Judge from the thumbnail sheet, the title, the channel, the length and the tags. You are not watching the video. When those do not settle a field, use the `unclear` value. A wrong `yes` costs more than an `unclear`, because a `yes` can send a team to copy an existing work.

## Fields

Write one object per video, in the batch's order.

| Field | Values |
| --- | --- |
| `video_id` | Copied from the batch file. |
| `title_meaning` | One plain English line saying what the title says. Not a literal translation, not a review. |
| `look` | `anime`, `manga`, `story-toon`, `3d-or-ai-comic`, `photoreal`, `live-action`, `other` |
| `based_on` | `original`, `reupload`, `recap`, `fan-work`, `official`, `paid-promo`, `import`, `not-a-story`, `unclear` |
| `trope` | An exact name from `scripts/youtube_trope_vocabulary.json`, or `new: <name>`, or empty. |
| `trope_description` | Required with `new: <name>`. One sentence in the style of the vocabulary's descriptions. |
| `copyable` | `yes`, `no`, `unclear` |
| `note` | Optional. The one fact that decided a close call. |

## Look

- `anime`: colour illustration or animation in an anime style, including AI-illustrated story videos.
- `manga`: black-and-white comic panels.
- `story-toon`: simple flat cartoon or webtoon drawing, the Korean 썰툰 and 영상툰 style, and Japanese スカッと漫画 with the same flat look.
- `3d-or-ai-comic`: rendered 3D or glossy semi-real AI comic art, common in dubbed Chinese imports.
- `photoreal`: AI or CGI that reads as live action.
- `live-action`: filmed people.

`anime`, `manga` and `story-toon` are the drawn looks.

## Based on

- `original`: a story the channel made. Typical signs: a small channel, a designed colour thumbnail with the hook written on it, a length between a few minutes and about two hours, a title that tells the whole premise.
- `reupload`: someone else's published manga or TV anime uploaded as a compilation. Typical signs: black-and-white panels, a chapter or episode range in the title (`1~52`, `第1話〜第24話`), several hours long, a channel whose name is in an unrelated language or about an unrelated subject.
- `recap`: a summary or review of an existing work. Titles carry words such as `애니리뷰`, `결말포함`, `解説`, `ネタバレ`.
- `fan-work`: a new piece built on an existing work, such as an AI live-action remake or a "descendants of" story.
- `official`: a studio or publisher's own upload.
- `paid-promo`: an advertisement for an app, a platform or a title.
- `import`: a dubbed or subtitled foreign production whose source you cannot name.
- `not-a-story`: an explainer, a ranking, a tutorial, a commentary, a music video.
- `unclear`: it could be original or an existing work and nothing on the card settles it.

A retelling of a named radio or TV show's listener stories is `recap`, not `original`. An anonymous anecdote channel that writes its own scripts is `original`.

## Trope

Name the engine, not the setting. "Exiled healer" and "exiled mechanic" are the same trope. Check the video against each vocabulary entry in turn and pick the one whose description fits. Read the descriptions, not only the names.

Propose `new: <name>` only when no entry fits and you can state the engine in one sentence that would also describe a different story. Leave `trope` empty when the video is not a story or you cannot tell what happens in it.

## Copyable

`yes` needs all three: a drawn look, `based_on` equal to `original`, and a trope. Use `unclear` when it would be `yes` except that `based_on` is `unclear`. Everything else is `no`. A photoreal original is `no` here: it is a real signal, but this pass is for drawn work.

## The existing-work check

Every `yes` is checked once more before it counts. The check reads the video's own description and tags first, then searches for a published manga, light novel, web novel, webtoon or anime with the same title or the same distinctive premise. It writes `existing_work` as `yes`, `no` or `unclear` with the evidence it found. Only `no` clears the video to adapt.

First record what the description and tags say, in `description_says`:

| `description_says` | When | Then |
| --- | --- | --- |
| `names_source` | They name where the story comes from: a published work, a broadcast or radio show, another creator, or that the video is a retelling or secondary creation. | `existing_work` is `yes`, and the evidence quotes the description. If it says only that some of the channel's videos are retellings, it is `unclear` with `unclear_why` `close_work` and the source in `work`. Never `no`. |
| `own_work` | They say the channel made the story itself (its own series, credits for its own planning, story or drawing) and name no source. | Still search, because a channel can call a retelling its own. A published work with the same title or distinctive premise means `yes`. If the searches ran and found no such work, it is `no`. |
| `silent` | They say nothing about where the story comes from, or are empty. | The searches decide, as below. |

A viewer's anecdote that the channel turned into its own cartoon is the channel's own work. The listener stories of a named broadcast or radio show are a source.

For `names_source` and `own_work`, copy the words that say it into `description_quote`: exact words from the description, or one whole tag. The script refuses a quote it cannot find in that video's description or tags. Spacing, case and punctuation may differ.

Unless the description names a source, run at least two searches per video: the title's distinctive phrase on its own, and that phrase or the premise with a format word (manga, novel, web novel, webtoon). Record the queries you ran in `searched`. The script refuses a row with fewer than two different queries, except when the description names a source or `unclear_why` is `no_search`. `evidence` is one sentence naming what the results showed for this video, never a sentence reused across videos.

What a search result means: an original story has no footprint on the web, so few results, or only unrelated works, is what an original looks like. That is `no`, not `unclear`. `existing_work` is `no` when the searches ran and none of the results is a published work with the same title or the same distinctive premise. This holds for a `silent` description and for `own_work` alike.

Every `unclear` says why in `unclear_why`:

- `close_work`: a specific published work has a close premise but is not clearly the same story. Name it in `work`.
- `no_search`: the search tool did not run or returned an error.
- `nothing_found`: only when the description is `silent` and the title states no premise to search for (a single common word or stock phrase, such as a video titled just 동거, "Cohabitation"), so no search can tell either way. With `own_work`, such a title is still `no`.

A video that is not cleared keeps every reason it earned, in `not_cleared_because`, and every page that mentions it says why.

## Script read

The judges never open a video. After the first merge, each copyable video's own captions are fetched, and you read them. `judging/teardown/<video_id>.json` holds an excerpt of the transcript with times (`lines`), the stretches the excerpt covers (`windows`), the most replayed stretches (`peaks`) and the chapters. The excerpt is the first ten minutes, a window around each peak and the last two minutes.

Write one `judging/teardown/<video_id>.read.json` per video.

| Field | What to write |
| --- | --- |
| `video_id` | Copied from the source file. |
| `opening_line` | `{at_s, native, meaning}`: the first line spoken, copied from `lines` exactly, the second it starts, and what it means in plain English. |
| `hook_type` | `payoff-first` (opens on the climax or its line, then goes back), `insult-or-threat` (opens on someone belittling or threatening the lead), `question` (opens by posing the mystery), `premise-narration` (a narrator states the setup), `mid-scene` (an ordinary scene with no hook device), `other`. |
| `premise_clear_by_s` | The second by which a viewer knows who the lead is and what is unfair or at stake. |
| `unfair_moment_s` | The second the wrong is done to the lead. `null` when the excerpt does not show it. |
| `turn_s` | The second the tables turn. `null` when the excerpt does not show it. |
| `beats` | 4 to 8 objects `{at_s, beat}` in time order, each a plain sentence, each inside a window. |
| `peak_lines` | One object per entry in `peaks`: `{start_s, native, meaning, what_happens}`. `native` is a line spoken at that peak, copied from `lines`. |
| `voice` | `narrator`, `dialogue` or `mixed`. |
| `trope_fits` | `yes`, `partly` or `no`: does the script show the trope the judge named from the title? Add `trope_note` unless it is `yes`. |
| `existing_work_named` | The published work the script or its credits name as the source. An empty string when there is none. |

Copy every `native` line from `lines`. The validator checks each one against the transcript and refuses a line that is not there. Auto captions drop punctuation and mis-hear names, so quote what is written, not what was meant.

A time is evidence. Write `null` before you guess one. In a compilation of several stories, read the first story and say so in the first beat.

A video whose script names a published work, or whose `trope_fits` is `no`, is not cleared at the next merge, with that reason added to any it already has.

## Show cards

After the merge, every trope with a copyable video gets a show card. `judging/cards.json` holds each card's numbers and its model videos. You write the story half: one object per card in `judging/renditions.json`, as `{"cards": [...]}`.

| Field | What to write |
| --- | --- |
| `market`, `trope` | Copied from the card, unchanged. |
| `engine_beats` | 3 to 5 sentences: the trope's turns in order. Each beat must hold for every model video on the card, so it names no setting, job or object. |
| `renditions` | Exactly 3 objects `{world, premise}`. Each puts the same beats in a different world. `world` is a few words. `premise` is one sentence a person could start a brief from: who, where, the unfair moment, the turn. |
| `hook` | The first three seconds, as one image or one spoken line, by the runbook's hook rule (`docs/content-ops/runbook.md`, "The hook: the first three seconds"). |
| `title_pattern` | `{native, meaning}`. `native` is a title skeleton in the market's language built from the words the model titles share, with the story's own parts as slots in angle brackets. `meaning` says it in English. |
| `avoid` | What belongs to one model video, or to a work its existing-work note names, and must not be reused: a named item, a job paired with its device, a signature scene. An empty list when nothing is that specific. |
| `episode_plan` | Only when a model video on the card has a `script`. Takes 1 to 4 in order, each `{take, does, evidence}`. `does` says what that 15-second take must do in an episode of our own, in one or two sentences, with three spoken lines at most. `evidence` names the model-video fact it rests on, with the time: "2 of 3 open on the insult at 0:00". |

When a card's model videos have a `script`, write the `hook` and the `episode_plan` from the scripts, not from the titles. The quoted lines are evidence of what works. Never carry one into `hook`, `does` or a rendition.

A rendition keeps the engine and changes everything else: the world, the lead's job, the object the turn hangs on, the stakes. None of the three worlds may be a model video's world, and no rendition uses a real person, an existing character or a title from the card. Write for the card's market, in English.

An example card gets renditions like any other. The page marks it as not evidence of demand.
