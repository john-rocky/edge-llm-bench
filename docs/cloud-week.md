# LiteRT-LM, llama.cpp and MLX (Swift package) on cloud phones, every week

By default, `./bench cloud-week` rents phones from Google's Device Run (part of the Developer Device Platform, DDP) and pays for them from your own Cloud project. On both Android phones in the default week, LiteRT-LM and llama.cpp take turns on the CPU. LiteRT-LM also runs on both GPUs. The Galaxy S26 uses the Snapdragon build of llama.cpp on the CPU and GPU. The Pixel 9 uses the general build on the CPU only. The page names the build. On an iPhone, MLX (Swift package) takes its turn beside them. All three use the GPU there, and LiteRT-LM also runs small models on the CPU. The iPhone needs no Mac, no Apple account and no signing key.

On a Galaxy S26 the Snapdragon build of llama.cpp reads a prompt of about 1,000 tokens faster on the CPU than the general build; how much depends on the model.

For the cloud phones together you get the records, one page and one short text about what changed since the last run.

For a first result you set up four things, for the weekly run on GitHub fifteen. The weekly run starts from a repository of your own whose branch is called `main`.

## The first result

You need [`gcloud`](https://docs.cloud.google.com/sdk/docs/install), `python3` (tested with 3.12), `curl` and a Cloud project with billing.

1. Sign in: `gcloud auth login`.
2. Turn on Device Run: `gcloud services enable devicerun.googleapis.com --project=<Cloud project>`.
3. Make a bucket: `gcloud storage buckets create gs://<bucket> --project=<Cloud project>`.
4. If the project is not your own, ask its owner to do 2 and 3 and to give you two roles:

```bash
gcloud projects add-iam-policy-binding <Cloud project> --member=user:<your address> --role=roles/devicerun.admin --condition=None
gcloud storage buckets add-iam-policy-binding gs://<bucket> --member=user:<your address> --role=roles/storage.objectUser
```

A role with only `devicerun.sessions.create`, `devicerun.sessions.get` and `devicerun.sessions.delete` does in place of the first one.

Then write two values and start:

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench
cd edge-llm-bench
git sparse-checkout set --no-cone '/*' '!/results/raw/'
export BENCH_CLOUD_PROJECT='my-project' BENCH_CLOUD_BUCKET='my-bucket'
./bench cloud-week --first --dry-run    # what it would do and cost; needs no account
./bench cloud-week --first
```

This measures one model, Qwen3.5 0.8B, on one Galaxy S26: about 10 phone minutes and 0.81 dollars, 2.24 dollars at most. The clone takes about 65 MB of disk space; the raw records of our own measurements, about 1 GB, stay out. The dry run lists the runtimes in each job. It downloads the engine programs, 0.8 GB unpacked. The first run sends them and 1.6 GB of model files through your computer into the bucket. On a slow line that takes longer than the measurement. Later runs find them there. If the bucket does not exist, check the spelling in the error message. With `CI` set, the message hides the name.

For an iPhone, add `--device iphone16pro-18-3`: Qwen3 1.7B in LiteRT-LM, llama.cpp and MLX (Swift package) on an iPhone 16 Pro, about 14 phone minutes and 1.18 dollars, 2.41 dollars at most, with 3.1 GB of model files.

To see a whole run without an account or `gcloud`, `./bench cloud-week --first --stand-in` runs the real program with the real list against a stand-in for Google's services on your own computer, in about a minute: the page, the short text and the last line say that these are made-up numbers from the stand-in. The model names, file sizes and hashes come from the list. No model files are downloaded.

The last line of the output says how it ended and where the page is.

The short text lies beside the page, in `digest.txt`. The output itself holds no speed.

## Every week

Do fifteen things once. You have 1, 2, 4, 6 and 8 from the first result, and 12 to 14 are only for a message in your chat. In the commands, `../edge-llm-bench` is your clone of this repository: from 7 on you work in a folder of your own repository beside it.

1. Make a Cloud project with billing.
2. Install [`gcloud`](https://docs.cloud.google.com/sdk/docs/install).
3. Install [`gh`](https://cli.github.com), GitHub's own program.
4. Sign in to Google: `gcloud auth login`.
5. Sign in to GitHub with `gh auth login`.
6. Get this repository: `git clone --depth 1 --filter=blob:none --sparse https://github.com/john-rocky/edge-llm-bench && git -C edge-llm-bench sparse-checkout set --no-cone '/*' '!/results/raw/'`
7. Go to the folder that holds `edge-llm-bench` (after the first result: `cd ..`). Make your repository there and go into it: `gh repo create <owner/name> --private --add-readme --clone && cd <name>`. One that you have does too: clone it into the same folder. The workflow has to lie on its branch `main`.
8. Make a bucket: `gcloud storage buckets create gs://<bucket> --project=<Cloud project>`.
9. Turn on four services: `gcloud services enable devicerun.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com --project=<Cloud project>`.
10. Let one workflow of your repository start phones, without a key: `PROJECT=<Cloud project> BUCKET=<bucket> REPOSITORY=<owner/name> sh ../edge-llm-bench/scripts/cloud_week/sign_in.sh --go`. It makes a role, an account, the sign-in and four secrets. Without `--go` it only prints its commands, and `--undo` takes them back: [Sign-in without a key](cloud-week-sign-in.md).
11. Write the workflow [weekly-phones.yml](examples/weekly-phones.yml) into your repository, with the sha of the commit that it is to run: `mkdir -p .github/workflows && sed "s/FULL_SHA_OF_A_COMMIT/$(git -C ../edge-llm-bench rev-parse HEAD)/g" ../edge-llm-bench/docs/examples/weekly-phones.yml > .github/workflows/weekly-phones.yml`. What is wrong or untried in that commit stands in its own guide, under [Known on this version](#known-on-this-version).
12. In your chat, make an incoming webhook that takes `{"text": "..."}` (Slack's does).
13. Copy [tell-chat.sh](examples/tell-chat.sh), which posts to it, and name it in the settings: `cp ../edge-llm-bench/docs/examples/tell-chat.sh . && echo '{"tell": "sh tell-chat.sh"}' > cloud-week.json`
14. Store the webhook's address as a secret: `gh secret set TELL_TO --repo=<owner/name>` asks for it.
15. Git needs a name and email address for the commit. If you have not set them on this computer, do it once. Replace the examples with your own details.

    ```bash
    git config --global user.name "Example Author"
    git config --global user.email "author@example.com"
    ```

    Commit and push: `git add -f .github/workflows/weekly-phones.yml tell-chat.sh cloud-week.json && git commit -m "Weekly run on cloud phones" && git push`. Without a chat, name the workflow alone.

To start the first run at once, open your repository on github.com, go to the Actions tab, choose "LLM speed on cloud phones" and press "Run workflow". Else wait for the schedule.

The workflow starts every day. Once a week it measures, on all other days it ends within minutes and costs nothing. The first copy of the model files into the bucket takes about 20 GB for an ordinary week, 26 GB with a new LiteRT-LM release or 21 GB with a new llama.cpp release. Google bills the storage separately.

A run that was cut off goes on at the next start, and its jobs are not paid again. A run that gave no number at all is started anew, at most twice, and those phone minutes are paid again.

If a number changed, for better or worse, is missing or came late, the job ends red. It also ends red when only the next run can decide: a number of LiteRT-LM (the setting `subject`) is more than 5 % lower, or any other number moved by more than 20 %, up or down, of every engine. The two limits only say when you are called; whether a number changed follows one rule for every engine and both directions. When the next run shows it again, the job ends red once more. If that run does not show it, the text says so and the job stays green. A loss that a run with both versions showed is ended only by a later run that has both again. Once the new release runs alone, the report gives its number and the day. A further drop turns the job red again. GitHub can send a mail about a red job to the person who wrote or last changed the schedule. The log says that there is news, never a speed.

GitHub can start a scheduled run hours late or skip it entirely. The next day's start picks up any work that was due. A monitor that expects the daily `alive` signal can tell you when no run came. Another scheduler can start the workflow by name with `gh workflow run weekly-phones.yml -f settings=cloud-week.json`. GitHub treats this as a manual start, so it sends no `alive` signal.

In a public repository GitHub switches a schedule off after 60 days without activity in the repository. If the Actions tab shows no recent run, check whether the schedule is still on. To turn it back on, run `gh workflow enable weekly-phones.yml --repo=<owner/name>`.

**If your company does not allow a workflow of another owner,** copy [cloud-week.yml](../.github/workflows/cloud-week.yml) too and call the copy; the lines for it are in weekly-phones.yml. The copy still uses two actions, one of GitHub and one of Google.

If some runs fail but every row still has a number, the last line names the failures each week without changing the exit code. A crash that makes news in week one makes news again in weeks two, five, nine and every fourth week after that while it continues.

**A daily run beside the weekly one** needs a second settings file with its own `name`. The name keeps runs, money and page apart: the limits of both files add up. Take [cloud-daily.json](examples/cloud-daily.json): the measurements of the first result, each day, about 6 dollars a week and 8 at most. On warm phones the waits can use the limit up before the seven days are over; the days that are left then measure nothing and end with exit code 3. From April 2027, at 0.20 dollars a minute, that is 14 and 18 dollars a week: set `dollars_per_week` to 18 then. Both runs belong in the one file weekly-phones.yml, because the sign-in lets only that file in; the lines for it are there. To stop a daily run, add `--settings cloud-daily.json` to `./bench cloud-week --stop`.

**Without GitHub,** let any scheduler start the command once a day. As a line of a crontab:

```
17 3 * * * cd '/path/to/clone' && PATH='/path/to/gcloud/bin':$PATH BENCH_CLOUD_PROJECT='my-project' BENCH_CLOUD_BUCKET='my-bucket' EDGE_LLM_BENCH_SCHEDULED=1 ./bench cloud-week >> cloud-week.log 2>&1
```

Set [`tell`](#settings) there too. Without it you learn that a number got slower only from the last line of that log, the page, `page/digest.txt` or `page/changes.json`.

That computer has to stay signed in. A company can let a sign-in with `gcloud auth login` end after 1 to 24 hours. A virtual machine in Google Cloud signs in as its own service account: give that account the two roles above, and the machine the access scope `cloud-platform`.

## What it costs

`dollars_per_week` is the limit: 36 dollars, and 55 in a week with a new release. Run `./bench cloud-week --dry-run` to see which week you have before you pay. The next week may begin six and a half days after the last one began. A start before that measures nothing and costs nothing, unless the last run is not finished or gave no number at all.

| | Phone minutes | Dollars |
|---|---|---|
| A week on a Galaxy S26, an iPhone 16 Pro and a Pixel 9 | 391 | 32.45 |
| The iPhone alone | 84 | 6.95 |
| The three phones, with a new LiteRT-LM release beside the old one | 603 | 50.07 |
| The iPhone alone, with it | 119 | 9.86 |
| The three phones, with a new llama.cpp release beside the old one | 588 | 48.84 |
| The three phones, with ExecuTorch too (`"executorch": true`) | 396 | 32.85 |

These are dry runs with the default limits at 0.083 dollars per minute. The tests use the published model sizes and stand-ins for the engine programs. With the downloaded programs the time to copy them can add a little to the estimate.

The ordinary week takes six models on the Galaxy S26, four on the iPhone 16 Pro and four on the Pixel 9. It leaves out Qwen3 1.7B on the iPhone 16 Pro and Pixel 9 because the default week measures it only on the Galaxy S26. It also leaves out Qwen3 0.6B on the Pixel 9 because the default week keeps room for Qwen3 1.7B on the Galaxy S26. The dry run, the log and the results page name these choices. Only a cut to the requested list gives exit code 3.

Qwen3.5 0.8B and LFM3 1.7B each have an optional second job on the first Android phone. An ordinary default week asks for neither. A new LiteRT-LM release runs beside the old one on the first three Pixel models, leaving out LFM3 1.7B there, and in both second jobs on the Galaxy S26. With a new llama.cpp the Pixel keeps four models and only Qwen3.5 0.8B gets its second job. If both releases change together, the default takes four models on the Galaxy S26 and three on each other phone, without second jobs.

A second job uses a smaller published file for each runtime, between 4 and 8 bits. The files differ in their bits, so these numbers say how fast each runtime is with its own file, not which runtime is faster. For LFM3 1.7B it also compares two LiteRT-LM files on the GPU, an older and a newer one, in turns.

Choosing devices, model counts, weekly limits, lists or a build of your own asks for the second jobs too, where the model is in the list. Even writing the default weekly limits explicitly does this. The limit can then cut the list. For the default model counts with both second jobs, set `"dollars_per_week": {"normal": 38, "release": 64}`. The estimates are 34.91 dollars and 59.63 with a new LiteRT-LM release.

To include Qwen3 1.7B on the Pixel 9, set `"models": {"android": 6}` and `"dollars_per_week": {"normal": 40, "release": 68}`. The estimates are 37.39 dollars and 64.09 with a new LiteRT-LM release. At 39 dollars the last second job still falls out. To include it on the iPhone too, use `"models": {"android": 6, "iphone": 5}` and `"dollars_per_week": {"normal": 42, "release": 70}`. That buys all 19 jobs at an estimated 38.99 dollars, or 66.18 with a new LiteRT-LM release. Check the dry run for two releases together.

The price of a minute is Google's during the public preview. [From April 2027 Google names 0.20](https://cloud.google.com/products/developer-device-platform), and from 1 April on the command counts with that. The limits stay and pay for fewer jobs. At that price, for the default model counts with both second jobs, set `"dollars_per_week": {"normal": 90, "release": 152}`. The text of `tell` warns of the price change once in March and once in April.

In a week with a new version, each row that both versions run on an Android phone's CPU starts once more than usual, in both versions: a phone sometimes lowers its CPU clock between two starts, and such a pair does not count.

The lab holds the CPU clock of the Galaxy S26 below its maximum, and a run on the CPU can lower it further for a minute or two. So each run on its CPU first waits until the clock is back, for two minutes at most. On cool phones this takes no time. On warm ones it can add up to 50 minutes and 4.17 dollars to a week, more in a week with a new release: `--dry-run` says how much. The limit counts these minutes too, so in a week on warm phones the last jobs of the list can fall out: `--dry-run` names them, and the run itself then ends with exit code 3.

On a phone a new release runs beside the old one for two weeks so the second week can confirm a drop seen in the first. If the CPU clocks differed at the start or one version gave too few numbers, the comparison can take up to four weeks. Then the new release runs alone, including on models left out during those weeks, and a week costs about what it did before. On a computer without the results of these weeks, `--dry-run` shows a week with both.

A job is sent only if the most it can cost still fits. If the money is short, the second jobs are left out first, then new versions, then models, each from the end of the list. [A build of your own](#settings) is never left out while its model is measured. `--dry-run` names what is left out. This order follows the estimates: when the phones are slower than estimated, the last model can be left out although a new version was measured before it. The limit binds this program only; nothing in Google Cloud stops the bill.

**A shared spending limit.** Put an executable file named `~/.config/edge-llm-bench/before-paid-job` on each computer that sends jobs. After the weekly limit check, the runner passes two arguments. The first is the lab timeout in minutes multiplied by the price per minute, in dollars with two decimals. The second is the job name. The weekly limit also allows time for file transfers. Only exit 0 within 30 seconds lets the job go ahead. A refusal or a file that cannot run ends that job and the week continues. The runner shows the command's output. A missing file changes nothing. `--dry-run` says when the file is there and never runs it.

Run `mkdir -p ~/.config/edge-llm-bench`, save this example as the file and run `chmod +x ~/.config/edge-llm-bench/before-paid-job`. It reserves up to ten dollars per day in a text file in your home folder. It uses `flock` on Linux so simultaneous runs sharing the file take turns. Reservations stay even if a job runs short or the lab refuses it.

```sh
#!/bin/sh -e
file="$HOME/phone-$(date +%F)"; exec 9>>"$file.lock"; flock 9; touch "$file"
awk -v cost="$1" '{used=$1} END {sum=used+cost; if (sum>10) exit 1; printf "%.2f\n", sum}' "$file" > "$file.tmp"
mv "$file.tmp" "$file"
```

On an iPhone the old and the new version start one after the other, once for each row. They change places from week to week, because a phone can be slower in the second of two starts. So no change is called on an iPhone before both orders are measured, which takes two weeks.

To stop a run, start `./bench cloud-week --stop` on any computer with your sign-in and the two values: it cancels the jobs that are on a phone. A job that you cancel on GitHub leaves the phones running, and its run goes on with the next start, 16 minutes later at the earliest. To end the weekly run for good, take weekly-phones.yml out of your repository, run `sign_in.sh --undo` and delete the secrets `TELL_TO` and `HF_TOKEN`. The bucket stays, and Google bills its storage until you delete it.

In a private repository GitHub counts the minutes of the job against your plan. Up to eight jobs run at once. The limit reserves the most each can cost, so later jobs may have to wait. By the estimate GitHub waits about 135 minutes for an ordinary week or 205 with a new release, plus setup and transfers. The workflow stops after 350 minutes per start. [GitHub Free](https://docs.github.com/en/billing/concepts/product-billing/github-actions) includes 12 dollars a month. At 0.006 dollars a minute these are 2,000 minutes, and a month of weekly runs with the daily starts between them needs about 650 minutes for ordinary weeks.

## ExecuTorch beside them

`"executorch": true` in the settings adds ExecuTorch for Qwen3 0.6B and 1.7B on the CPU only, on the Galaxy S26 with the default model counts. It adds about 5 minutes and 0.40 dollars to an ordinary week, and once 1.6 GB of model files. `./bench cloud-week --dry-run` prints a week with it and without it.

ExecuTorch then runs in turns with the two others. The bench publishes the ExecuTorch files of these two models, made from the original weights at the same 4 bits: [how](executorch-arm-v1.md#on-cloud-phones). ExecuTorch's speeds come from the first pass of a new process, those of the two others from a pass after a warm-up, so the page names no faster one between them.

In a cloud week, ExecuTorch has not run yet with Qwen3 1.7B, nor on any phone but the Galaxy S26.

## Whose code runs with your sign-in

The workflow runs the code of this repository at the commit whose sha you wrote. The list of models is that commit's too, and so is the cost limit if your settings name none. A later change here does not reach you until you write another sha. The last line of each run says how old your version is.

When `new_releases` is on, the week checks the published program index, which gives the size and SHA-256 of every file. This is how it finds a new release. GitHub can still hand out the older index up to five minutes after a change, so a week that begins in these minutes does not measure a release that has just come out. In a week on cloud phones the programs run on the phone, not on the machine that holds your sign-in. A week with a new release may cost more, up to the second amount of `dollars_per_week`, unless your settings name one number for both. `"new_releases": false` turns this off.

[Your Mac](weekly-on-your-mac.md#a-new-release) takes a first look at a new LiteRT-LM or llama.cpp between weeks. Set `"first_look": false` to skip this look. The week downloads the newest published Mac program for a newer LiteRT-LM and checks its sha256 in the index. The two programs take turns on the first six models that fit (`beside_models`). After the comparison the new program runs all three runtimes and becomes the pin for the next look. Set `"new_releases": false` to turn both off and stay on the program of your checkout.

With `"new_models": true` a run also takes the newest list of models from here, so a model that we add is measured without another sha. On a Mac the list and its file tables come from the same commit. On cloud phones your dollar limit stays the one of your settings or of your commit, so when the list has grown, the last jobs of a week may no longer fit, and the run ends with exit code 3. Do not set it when you [put a model into the list](model-list.md) of your own clone: the public list then counts, and a line of the run says so.

If your version cannot read the newest index or list, or it cannot be fetched, a run goes by the one of its own version. It says so every time, in the last line and through `tell`, and its exit code is 1.

We build LiteRT-LM for Android from the tag of its release. A new release is measured in the first week that begins after our build is out. With `first_look` it does not wait for that week. A new llama.cpp is measured on the Android phones, beside the old one, in the first week after we have checked it and named it in the index; its files come from its maker. On the iPhone, llama.cpp and MLX (Swift package) each have their own app, so their versions change only when we release new apps.

## Settings

A file `cloud-week.json` changes the defaults. It lies where you start the command, or at the top of the repository that holds the workflow. Without it a run measures the default week. If nothing may start when the file is missing, give it another name, for example `phones.json`, and replace `cloud-week.json` with that name in the input default, run name and settings expression in weekly-phones.yml. A run that does not find it then ends with exit code 2 and costs nothing. In a fork of this repository git ignores the file, and `cloud-daily.json` too, so that the names of your project and bucket do not become public by accident: leave these two out of it and add it with `git add -f cloud-week.json`.

| Setting | Default | |
|---|---|---|
| `project`, `bucket` | | or the two variables above |
| `this-phone` | see [its defaults](weekly-on-your-phone.md#every-week) | The hours, limits and USB serial of your Android phone. |
| `devices` | `["m1q-36", "iphone16pro-18-3", "tokay-35"]` | Device Run ids for the Galaxy S26, iPhone 16 Pro and Pixel 9, or `this-mac` for [your Mac](weekly-on-your-mac.md) and `this-phone` for [your Android phone over USB](weekly-on-your-phone.md). The cloud Android ids are in [android/ddp/devices.json](../android/ddp/devices.json). |
| `dollars_per_week` | `{"normal": 36, "release": 55}` | or one number |
| `dollars_per_minute` | `0.083`, from April 2027 `0.2` | Google's price for a phone; write your own if you pay another one |
| `days_between_runs` | `7` | the next run may begin this many days after the last one began, less 12 hours. An earlier start can resume work or take a first look if one is due. A week that gave no number can also be retried sooner. |
| `name` | `"week"` | small letters and digits; also the folder in the bucket. A second settings file needs its own; one for [your Mac alone](weekly-on-your-mac.md) needs its own `results` instead |
| `models` | `{"android": 6, "iphone": 4, "tokay-35": 4}` | how many models of our list, from its top: one number for all phones, or one for a kind of phone or for one phone's id. What you do not name keeps its default, but a number for `android` holds for the Pixel 9 (`tokay-35`) too |
| `lists` | | your own lists of measurements, `{"android": "my.cells", "iphone": "other.cells"}`, in the form of ours for [Android](../matrices/ddp-weekly-v1.cells) and for the [iPhone](../matrices/ddp-iphone-weekly-v1.cells) |
| `gpu_memory` | `false` | `true`: the records of the GPU rows on Android phones also hold the GPU memory of the engine's process ([how it is read](../methodology/android.md)). What the reads cost a run's speed has not been measured yet, so it is off |
| `executorch` | `false` | `true` also runs ExecuTorch for two models: [ExecuTorch beside them](#executorch-beside-them) |
| `first_look` | `false` on cloud phones, `true` on [this Mac](weekly-on-your-mac.md#a-new-release) when `new_releases` is on | With both, omit it to enable looks on the Mac alone. On cloud phones `true` measures a new release on the first cloud Android phone and checks what moved at least 12 hours later. In the last 36 hours before a weekly run, the look waits for that run. An open cloud look can finish after you set this to `false`. Use `--stop` to end it. On `this-phone`, new releases are measured in the week. |
| `dollars_per_release` | `5` | the limit of all these measurements of one release together, apart from the week's. A job that Google does not end counts with the most it can cost |
| `engines` | | your own builds of LiteRT-LM: `[{"label": …, "archive": "gs://…", "sha256": …}]` |
| `tell` | | a command that gets the path of a text when a number changed, when a number may have changed and the next run decides, when that run confirms it or does not show it any more, when a number that had recovered falls again, when a build of your own gave no number, or when a run did without something it was asked for or did not end well; examples for [a chat](examples/tell-chat.sh) and [a file](examples/tell.sh) |
| `alive` | | a command called once at the end of each scheduled start, even when nothing was due. It gets a file with one line giving the UTC time, what happened and when the next week may begin (`-` if still running or unknown). [Two ways to hear when the computer goes silent](weekly-on-your-mac.md#when-the-mac-does-not-start-at-all) |
| `hook` | | a command that gets each finished results folder, once at most |
| `results` | `"cloud-week-results"` | the folder for the results; on GitHub inside your repository, because the job looks only there for a changed number |
| `page_url` | | the address of the page, if you publish it yourself; the text and the last line name it |

An archive of `engines` is a `.tar.gz` with the Android programs `litert_lm_main` and `litert_lm_advanced_main` and the `.so` files they load, those for the GPU included. A build that cannot be used costs its own rows and no others. It runs on the Android phones only: an iPhone cannot run a build of your own, so `devices` has to name an Android phone. To compare two builds, for example before and after a change, give them two labels. The page sets each of them beside the release, and this command sets them beside each other, here with the labels `before` and `after`:

```bash
T=cloud-week-results/summary/device-runs.csv
./bench check-against $T --ours $T --where 'engine_version=own-before-*' --ours-where 'engine_version=own-after-*'
```

For each row of the newest run it prints both numbers and how many percent they lie apart; `theirs` is the first label. It gives no verdict, because two builds are two programs, and it ends with exit code 3.

With the default model counts and both second jobs, one build of your own adds about 18 dollars to an ordinary week (53.39 instead of 34.91). With a new LiteRT-LM release the estimate is 75.43 dollars. Set `"dollars_per_week": {"normal": 57, "release": 80}` to cover the maximum cost of each job as it goes out. With the limit of 36 dollars the dry run estimates 32.86 dollars. Your build then runs with three models on each Android phone, Gemma 4 E2B, Gemma 4 E4B and Qwen3.5 0.8B, including the second job of Qwen3.5 0.8B on the Galaxy S26. In such a week your build comes first: the limit leaves out a new release before it, and then whole models from the end of the list. On a model that stays, your build and the release it is compared with are both measured. Under a limit that leaves your build no job at all, nothing starts and nothing is billed: the last line names the smallest limit that is enough, and the exit code is 2.

A nightly build can be measured too, but the command does not find it by itself: after each build, copy the archive into your bucket and write its address and sha256 into `engines`, always with the label `nightly`. The records name it `own-nightly-` and the first 8 digits of the sha256. The page compares it with the release beside it. A number that is lower than in the run before is told too, with what the release read beside both, and the text says when `nightly` is another archive than before.

In a list of your own, give a LiteRT-LM row on the GPU four starts (`runs=4`). The first one builds a cache and does not count, and a comparison of two versions needs three that do: with fewer, a new release runs beside the old one for four weeks instead of two.

A list for the iPhone needs the names, sizes and sha256 of its model files beside it, in `other.files.json`, as [ours](../matrices/ddp-iphone-weekly-v1.files.json) has them. Its rows can set `runs`, `context-tokens`, `cool-wait`, `backend`, `turns`, `mlx-native-step`, `context-was` and `native-prompt` (an app that does not know `native-prompt=text` leaves the row out). A row that asks for anything else, for example `ynnpack=1`, is not measured: the command names the row and the setting before it sends a job, and ends with exit code 1.

A model file from a Hugging Face repository that is not public can be measured too: set `HF_TOKEN`, on GitHub as a secret of that name. Use a token that may only read that repository. The log names the models and their files, so let the repository with the workflow be a private one then.

`./bench cloud-week --dry-run` asks the Hub for the first byte of every model file that the planned jobs of your own lists need. It names the rows whose file it does not get, and its exit code is not 0 then. The same holds for a build of `engines` that it cannot use. Without a sign-in it cannot read your build at all: it then counts the build's rows like those of the LiteRT-LM release it starts from, says so, and checks nothing of the archive.

Every row of a list is read before anything is paid. A word that the command does not know, for example a misspelled one, or a row that stands there twice stops it with exit code 2 and the number of the line.

An Android list works without `my.files.json` beside it: each run asks Hugging Face for the files as they are on that day. With it, as [ours](../matrices/ddp-weekly-v1.files.json), every run takes the same files.

## Where the results are

They are in `cloud-week-results/` beside your settings, and in the bucket under `edge-llm-bench/week/`:

| | |
|---|---|
| `page/index.html` | the page: the speeds of the runtimes side by side and, where two files were asked the same 300 school maths questions, how many each solved. A file that got one of the four short questions of the [check of the model list](model-list.md) wrong is named at the end |
| `page/digest.txt` | the short text |
| `page/changes.json` | what changed, as data |
| `raw/` | the records of every phone and run; in the bucket one `.tar.gz` each |
| `summary/` | all records as one table (CSV) |

Speculative decoding is off except in the “With and without a helper model” table. A small model guesses the next tokens and the large model checks them. Some Gemma 4 files for LiteRT-LM include the helper (MTP). For MLX on a Mac the helper is a repository of its own, and the pair runs in MLX's Swift package or in `mlx-vlm`, a Python tool that others have built on MLX. On a Mac both llama.cpp rows use the pinned `llama-server`. The helper can be inside the model's GGUF or in a separate file. A [list](../matrices/README.md) can request both runs with `drafter=on` and `drafter=off`. On LiteRT-LM the list can pair `drafter=off` with `drafter=adaptive`, so the program decides when to use the helper. The runtime names end in `-drafter-off`, `-drafter-on` or `-drafter-adaptive`.

On your Mac, [`./bench helpers`](helper-models.md) lists the models you can measure with and without a helper and shows how to start.

`./bench page` writes `index.html`, and `./bench digest` writes `digest.txt` and `changes.json`. A run calls both when it has new results; with `--results <folder>` you can call them for any results folder. `digest` ends with exit code 0 when no change is certain, 10 when a number changed (no error), and 2 when it cannot read the folder. Two versions with fewer than three counted runs a side are usually "cannot tell" there (`cannot_tell` in `changes.json`): neither changed nor unchanged. Two runs a side are enough only for a large change whose runs do not overlap. With `--run` and the name of a folder in `raw/`, `digest` says what that run said when it was made, also after later runs.

Under "Slower" stands a command when the search can take the fall, which is a speed of LiteRT-LM on an Android phone. It looks for the release, the library or the commit behind it ([guide](engine-bisect-guide.md)). As printed, it shows the plan, with the price when the phones are rented, and bills nothing.

The three files in `page/` are those of the newest run, if the run may overwrite files in the bucket. Its text names those it could not replace. The bucket also keeps those of every run, as `page/0001.html`, `page/0001.txt` and `page/0001.json`. Where a run makes its page again at a later start, that one is `page/0001-2.html`, and so on. A record that comes back damaged is named and does not count; the other records of the phone do.

Keep all of `edge-llm-bench/week/`. Each run reads earlier records to compare versions and to see how much repeated runs of a version vary. Keep `automation/sessions/` until you have imported older archives, and keep a local run's `ddp/` until you have imported its folder. New archives include the session outputs the import needs. The models and programs in `automation/inputs/` are copied again as needed.

On GitHub the log hides the name of your bucket. Open `https://storage.cloud.google.com/<bucket>/edge-llm-bench/week/page/index.html` in a browser that is signed in with an account that may read the bucket.

`scripts/session_check.py` is not made for these folders. It checks the runs that this repository stores, and answers HOLD to any other.

`./bench check-against mine.csv` says whether a table of your own numbers agrees with the numbers stored in this repository ([how](check-against.md)).

### Bring a week from GitHub into your own records

In the checkout that keeps your records, on `main`, sign in to read the bucket and use the same settings file as the workflow. Set `BENCH_CLOUD_PROJECT` and `BENCH_CLOUD_BUCKET` if the file leaves them to GitHub secrets.

```bash
python3 scripts/cloud_week_import.py --new ../your-repository/cloud-week.json
```

You can run this every day. It reads new phone archives oldest first, checks them and runs the [usual post](dashboard-autopilot-v1.md) for each. It reports any missing session outputs and continues with the next archive. Phones that `other_repository` sends to another checkout are posted there. Without that checkout they are skipped. Add `--check` to preview, or `--no-post` to stop after copying the records.

For a daily import on the dashboard job's computer, set `cloud_week_settings` in its untracked `ops/local-paths.json` to the settings file's path and install the cloud week agent printed by `python3 scripts/dashboard_plists.py --out DIR`. It runs at 08:10 local time unless `cloud_week_at` names another time in `HH:MM` form. Give the agent the same bucket sign-in and environment as the manual import.

## How a run ends

| Exit code | |
|---|---|
| 0 | `open: N rows, the next call goes on` means N rows are left for the next start. Until an attached phone can be planned, the run says it goes on without giving a count. |
| 0 | complete, or nothing was due. If the last line says "less than was asked", the run did without something, for example the iPhone ran an older LiteRT-LM because no app with the new one is published; you need not do anything |
| 1 | a part is missing, for example the page or the number of a row; or the run did without something that you can put right, for example it could not read the newest index of engine programs; or a new LiteRT-LM release was not measured, because only one of its two Android builds is published; or an error interrupted the run; or the command of `hook` or `tell` failed; the text of `tell` is sent again by the next start. The last line says which |
| 2 | a setting, the sign-in, the bucket or a right is wrong, or the results folder lies on a disk that is not connected; nothing was billed |
| 3 | the limit cut the list |
| 4 | no number at all; it is tried again after six hours, twice at most |

## One line per run

Each run that is over adds one line to `cloud-week-results/runs.tsv`, and to the bucket, as `state/<run>/line.tsv`. It shows
whether the week runs without you. Its columns, with tabs, are these:

| column | what it says |
|---|---|
| `day` | the day the run ended, in UTC |
| `machine` | `cloud phone`, `Mac` or `phone` (an Android phone over USB), separated by commas when a run uses several kinds |
| `started_by` | `schedule`: a timer made every start of the run. `person`: somebody started it, went on with it (also with "Re-run jobs" on GitHub) or stopped it |
| `ended` | `complete`, or `stopped: ` and one of `a part is missing`, `the limit cut the list`, `no number`, `by hand` |
| `rows` | how many rows of the lists got a number |

The line holds no name, speed or price. In the public table of the runs, two runs that end on one day with the same line show as one.

## Known on this version

- Not every part of this has run on real phones yet:
  - Has run: one model at a time on a cloud Galaxy S26.
  - Has run: five models from an earlier weekly list on a cloud iPhone 16 Pro, in 92 minutes, with a number for 29 of 32 rows.
  - Has run once: the job on GitHub, in a repository of its own, started with the **Run workflow** button and signed in [without a key](cloud-week-sign-in.md). It measured Qwen3.5 0.8B on a cloud Galaxy S26: 9 phone minutes, a number for all 4 rows; `--dry-run` prints what a run will cost you. A second start after it said "nothing due" and cost nothing.
  - Has run once: the whole week on all three phones, started with that button: 86 minutes, a number for 78 of its 87 rows. The other nine were the iPhone's, lost where a job came back to an engine it had already used; that is repaired, and all nine have a number since.
  - Has run once: that job started by its schedule alone, almost seven hours after the set time. It measured Gemma 4 E2B on a cloud iPhone 16 Pro: a number for all 4 rows.
  - Has run only against a stand-in for Google's services: a new release beside the old one, a build of your own and a model file that is not public.
  - The records of the runs on real phones are not in this repository.
