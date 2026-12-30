# Discord cards

Two images for the TTFLab community, posted on Discord by the daily job:

| Card | Process | When | Content |
|---|---|---|---|
| Predictions | `predictions_card` | after the predictions | top 15 of tonight, Out and Doubtful players |
| Bilan | `bilan_card` | after `post_evaluation` | our top 10 of last night against the real scores |

The code is in [src/cards/](../src/cards/): `card_data.py` builds the content, `render_card.py` renders `card_template.html` with Chromium, `send_discord.py` posts the image and `publisher.py` runs the three.

## Rules

Predictions card:
- Ranking on the predicted TTFL score (Measure 2). Doubtful players are never ranked: the 4 highest predictions are listed apart. Out players are named if they average at least 30 TTFL this season (6 at most).
- The status is the one of the availability table of the day, if it changed since the predictions were made.
- The statuses keep the words of the injury report: Out, Doubtful, Questionable, Probable. The Doubtful line only appears if the report has a Doubtful player with a prediction.
- "Irrégulier" when the volatility (Measure 4, the spread of the last 20 scores) is at least 40% of the average of those games. Over 59 nights of 2026-27 (881 predictions of the nightly top 15), these players scored under 20 in 19% of their games, against 10% for the others. A limit in points (14) gave 13% against 15%, and flagged the best players for their big nights.
- The players of a game that has started are left out, and the subtitle says how many games have started.
- The time in the note is the publication time of the injury report (`report_time` in `nba_injury_report`), in Madrid time. Develop does not collect the report: it reads the one of the last production run, so its card can show an old time.

Bilan card:
- A pick that did not play is shown as "absent" and counts as a miss. The average leaves it out.
- The average error covers all the predicted players who played, not only our top 10. It is the global MAE of `post_evaluation`. The error on our top 10 is usually higher, as better players have a wider range of scores.
- The colour of the gap is its sign: green for better than predicted, red for worse. The star marks the picks in the real top 10.
- "Pas vus venir": the 3 best real scores outside our top 10. A Doubtful player can be there.
- Players level with the 10th real score all count as top 10.
- No card if a box score of the night is missing: its players would look absent. Once it is collected, run `bilan_card` again for that date.
- No card if there are no predictions for that night. It happens in develop, which only runs after a push.

The limits are constants (`CARD_*`, `BILAN_*`) in [common/constants.py](../common/constants.py). `CARD_SHORT_NAMES` holds the players known by another name than their last name.

## Posting again

Each posted card is saved in the output table `nba_discord_cards` (`card_type`, `game_date`, `content`). A new run on the same day compares its card with the last one:
- predictions: posted again if the players of the top 15 or their status changed, or if a new player is named Out or Doubtful. Different scores or a different order are not enough;
- bilan: posted again if anything changed.

If a table cannot be read, no card is posted. A table that does not exist yet counts as empty.

To force a post, delete the rows of that card and day from the table.

## Webhook

`DISCORD_CARDS_WEBHOOK_URL` holds the webhook of the channel. It is not the one of the alerts (`DISCORD_WEBHOOK_URL`). Anyone who has the URL can post in the channel, so it is never logged and never passed as an argument.

| Environment | Secret in Secret Manager |
|---|---|
| Production | `discord-cards-webhook-url` |
| Development | `discord-cards-webhook-url-dev`, for a private test channel |

**The secret must exist and be readable by the job's service account before a deploy**, or `gcloud run jobs update` fails. In Discord: channel settings > Integrations > Webhooks. Then, for each environment:

```bash
# Paste the URL, then Enter: it stays out of the shell history
read -rs URL && printf %s "$URL" | gcloud secrets create discord-cards-webhook-url-dev \
  --project ml-nba-project --replication-policy automatic --data-file=-; unset URL

gcloud secrets add-iam-policy-binding discord-cards-webhook-url-dev --project ml-nba-project \
  --member serviceAccount:nba-pipeline-dev@ml-nba-project.iam.gserviceaccount.com \
  --role roles/secretmanager.secretAccessor
```

`terraform apply` in `infra/envs/<env>` also gives this access.

## Trying a card locally

```bash
playwright install --only-shell chromium   # once
python main.py -p bilan_card -d 2026-12-26 -sm local
```

Without `DISCORD_CARDS_WEBHOOK_URL`, the image is saved in `databases/cards/` and nothing is posted. `predictions_card` needs a date with games that have not started. The rendering tests are skipped if Chromium is not installed.

## When a card fails

The error is in the log and the pipeline continues. The next run posts the card, or run the process again by hand. `Card text does not fit` in the log means that a text is cut in the image.
