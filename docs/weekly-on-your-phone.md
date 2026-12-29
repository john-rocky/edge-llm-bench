# The weekly comparison on your Android phone

## What you need

Use a Mac or Linux computer with Git, Python 3.9 or newer and
[Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) on your PATH.
Follow the first three commands in the [README](../README.md) to get the bench.
Stay in the folder of the clone. You need internet for downloads and no cloud account.

On an arm64 Android phone, turn on USB debugging in Developer options.
Connect it with a data cable, unlock it, run `adb devices` and allow this computer on the phone.
Leave it charging, cool and idle. If several phones are attached, unplug the others for now.

Each result can include a short code called `unit`. It tells your phone apart from others of the same model.
The results never store your phone’s serial number.

## First result

```bash
./bench cloud-week --first --device this-phone --dry-run
./bench cloud-week --first --device this-phone
```

The first command shows the list even without a phone. The second downloads and checks the programs
and files, then runs LiteRT-LM and llama.cpp in turns on the first model that fits.
Allow about ten minutes plus downloads. Open `cloud-week-results/page/index.html`.

## Every week

In a fresh clone, write the settings, check the plan and start a week.

```bash
echo '{"devices":["this-phone"]}' > cloud-week.json
./bench cloud-week --dry-run
./bench cloud-week --fetch
./bench cloud-week
./bench cloud-week --install-schedule
./bench cloud-week --schedule-status
```

The fetch is optional. It caches programs and files on the computer without installing them or starting a measurement on the phone.
The schedule checks every night for work due. Leave the computer awake and logged in.
To change the hours or choose among several phones, add a `this-phone` object beside `devices`.
These are its defaults. Set only the fields you need, then install the schedule again.

```json
{"serial":"","start":"01:00","end_by":"07:00","hours":6,"disk_gb":100,"memory_share":0.6}
```

## Stop and go on

Press Ctrl+C to pause. Repeat the command to start the unfinished model again.
A busy, missing, unauthorized or hot phone can wait for the next start, as can one
below 20% battery that is not charging. A manual start can begin at any hour.

## What runs

The [Android list](../matrices/ddp-weekly-v1.cells) and the [weekly settings](cloud-week.md#settings)
choose the models and new releases for the week. Use `executorch` to include its rows.
The plan explains omissions. The llama.cpp GPU rows need Adreno. Each file must fit the chosen
share of RAM. The phone keeps a tenth of its storage free, dropping finished models as needed.

## Results and removal

In `cloud-week-results`, read `page/digest.txt` or open `page/index.html`.
Each folder under `raw` has the session, records and runner log of a measurement.
Run `./bench cloud-week --remove-schedule` and use `./bench cloud-week --stop` to abandon an open week.
Keep any results you want. Remove the clone and `~/.cache/edge-llm-bench/this-phone`.
Only if the whole phone folder is yours to erase, run `adb shell rm -rf /data/local/tmp/llmbench`.
Turn off USB debugging if you turned it on for this.
