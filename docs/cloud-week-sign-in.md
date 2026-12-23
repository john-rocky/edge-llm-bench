# Sign-in without a key

`scripts/cloud_week/sign_in.sh` lets one workflow of one GitHub repository start phones in your Cloud project ([cloud-week.md](cloud-week.md)). No key is made, so none can be lost.

```bash
PROJECT=<Cloud project> BUCKET=<bucket> REPOSITORY=<owner/name> sh scripts/cloud_week/sign_in.sh
```

This prints the commands and changes nothing. `--go` runs them; it needs `gcloud` and `gh`, signed in as somebody who may give rights in the project and in the repository. `--undo` takes back what `--go` made for this repository, and touches nothing else. Take the workflow file out of the repository too: without the sign-in it fails every day.

| What it makes | What for |
|---|---|
| a role with three rights | start, read and cancel sessions of Device Run |
| a service account with this role | it may also read, write and delete the files of this one bucket; from 18 January 2027 [Google asks for the right to delete](https://docs.cloud.google.com/developer-device-platform/device-run/share-storage) from everybody who starts a session |
| an identity pool for GitHub | only the file `.github/workflows/weekly-phones.yml` on the branch `main` of this repository can sign in |
| four secrets in the repository | the names of the project, the bucket, the pool and the account |

**If somebody takes over the repository.** Whoever can push to `main` can start paid phone time, and can read, change and delete the files of the bucket: a command in `cloud-week.json` runs with the sign-in, too. It can also read the secrets `TELL_TO` and `HF_TOKEN`, so use a Hugging Face token that may only read the repositories of your lists. Nothing else in the project is open to them. But nothing stops the bill by itself: Google's pages name no quota on phone minutes, `dollars_per_week` binds this program and nobody else, and a budget alert only sends a mail.

- Use a Cloud project and a bucket that hold nothing else, and require a review for every change on `main`. If programs push to your `main`, give the workflow and its settings a small private repository of their own, and name that one as `REPOSITORY`.
- Let nobody else write into the bucket. The plan and the limit of a run lie there, so whoever can change them can start paid phone time.
- `--undo` closes the door: nobody can sign in any more. Phones that already run go on, and are billed, until their time limit; `./bench cloud-week --stop` cancels those of your own run.
- To stop all of it, take the project off its billing account: `gcloud billing projects unlink <Cloud project>`. Google describes how [a budget can do that by itself](https://docs.cloud.google.com/billing/docs/how-to/disable-billing-with-notifications). Costs are counted with a delay, so more than the budget can be spent before it acts.

After `--undo` the name stays taken for some weeks. For another `--go` in that time, add `NAME=<another name>`.
