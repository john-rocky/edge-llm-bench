#!/bin/sh
# Lets one workflow of one GitHub repository start phones in your Cloud project, without a key (docs/cloud-week-sign-in.md).
#
#   PROJECT=<Cloud project> BUCKET=<bucket> REPOSITORY=<owner/name> sh scripts/cloud_week/sign_in.sh [--go | --undo]
#
#   (nothing)   print every command of --go and of --undo; nothing is called and nothing changes
#   --go        run them. Needs gcloud and gh, signed in as somebody who may give rights in the project and the repository
#   --undo      take back what --go made for this repository, and nothing else
#
# WORKFLOW=<file>  the workflow of your repository that may sign in, on its branch main (default: weekly-phones.yml)
# NAME=<name>      the name of everything --go makes (default: edge-llm-bench). A deleted one stays taken for some weeks
set -eu
export CLOUDSDK_CORE_DISABLE_PROMPTS=1      # gcloud takes no for an answer instead of waiting for one

TAB=$(printf '\t')
LF='
'
stop() { echo "sign_in.sh: $1" >&2; exit 2; }
fits() {    # fits <variable> <its value> <what fits, as a pattern> <the same in words>
    case $2 in (*"$LF"*) stop "$1: there is a line break in it; $4" ;; esac
    printf '%s\n' "$2" | LC_ALL=C grep -Eqx "$3" || stop "$1: '$2' does not fit; $4"
}

PROJECT=${PROJECT:-} BUCKET=${BUCKET:-} REPOSITORY=${REPOSITORY:-}
BUCKET=${BUCKET#gs://} BUCKET=${BUCKET%/}
WORKFLOW=${WORKFLOW:-weekly-phones.yml} NAME=${NAME:-edge-llm-bench}
fits PROJECT "$PROJECT" '[a-z][a-z0-9-]{4,28}[a-z0-9]' "the id of your Cloud project"
fits BUCKET "$BUCKET" '[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]' "the name of a bucket in that project"
fits REPOSITORY "$REPOSITORY" '[A-Za-z0-9_-]+/[A-Za-z0-9._-]+' "owner/name of your GitHub repository"
fits WORKFLOW "$WORKFLOW" '[A-Za-z0-9._-]+\.ya?ml' "the file name of a workflow, without its folder"
fits NAME "$NAME" '[a-z][a-z0-9-]{4,27}[a-z0-9]' "6 to 29 small letters, digits and -"

ROLE=$(printf %s "$NAME" | tr - _)
ACCOUNT=$NAME@$PROJECT.iam.gserviceaccount.com
POOL="--project=$PROJECT --location=global"
SERVICES="devicerun.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com"
MARK="made by sign_in.sh for"       # and the repository: the description of all that --go makes. --undo touches nothing without it
AGAIN="Sign in with 'gcloud auth login' and 'gh auth login', then start this again."

# What --go and --undo run is this text, so what is printed is what is run.
make_it() { cat <<COMMANDS
# Two numbers: names can be given to somebody else one day, numbers cannot. And the name of the repository as GitHub writes
# it: the condition below compares it letter by letter.
NUMBER=\$(gcloud projects describe $PROJECT --format='value(projectNumber)')
ID=\$(gh api repos/$REPOSITORY --jq .id)
REPO=\$(gh api repos/$REPOSITORY --jq .full_name)
test -n "\$NUMBER"; test -n "\$ID"; test -n "\$REPO"

# 1. A role with the three calls the bench makes on phones: start a session, read it, cancel it.
gcloud iam roles create $ROLE --project=$PROJECT --title='$NAME: phones' --description="$MARK \$REPO" --permissions=devicerun.sessions.create,devicerun.sessions.get,devicerun.sessions.delete

# 2. An account with this role, and with the files of this one bucket (Device Run asks for the right to delete, too).
gcloud iam service-accounts create $NAME --project=$PROJECT --display-name='$NAME: phones' --description="$MARK \$REPO"
sleep 15    # until a new account is known everywhere
gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$ACCOUNT --role=projects/$PROJECT/roles/$ROLE --condition=None --format=none
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$ACCOUNT --role=roles/storage.objectUser --format=none

# 3. GitHub may sign in as this account: this one workflow file, on main, in this one repository.
gcloud iam workload-identity-pools create $NAME $POOL --display-name='$NAME' --description="$MARK \$REPO"
gcloud iam workload-identity-pools providers create-oidc github $POOL --workload-identity-pool=$NAME --issuer-uri=https://token.actions.githubusercontent.com --attribute-mapping=google.subject=assertion.sub,attribute.repository_id=assertion.repository_id --attribute-condition="assertion.repository_id == '\$ID' && assertion.workflow_ref == '\$REPO/.github/workflows/$WORKFLOW@refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding $ACCOUNT --project=$PROJECT --role=roles/iam.workloadIdentityUser --member="principalSet://iam.googleapis.com/projects/\$NUMBER/locations/global/workloadIdentityPools/$NAME/attribute.repository_id/\$ID" --format=none

# 4. The four secrets the workflow reads. They are names; none of them opens anything by itself.
gh secret set DDP_PROJECT --repo=$REPOSITORY --body=$PROJECT
gh secret set DDP_BUCKET --repo=$REPOSITORY --body=$BUCKET
gh secret set DDP_WIF_PROVIDER --repo=$REPOSITORY --body="projects/\$NUMBER/locations/global/workloadIdentityPools/$NAME/providers/github"
gh secret set DDP_SERVICE_ACCOUNT --repo=$REPOSITORY --body=$ACCOUNT
COMMANDS
}
undo_it() { cat <<COMMANDS
# The door first: from here on nobody new can sign in.
gcloud iam workload-identity-pools providers delete github $POOL --workload-identity-pool=$NAME --quiet
gcloud iam workload-identity-pools delete $NAME $POOL --quiet
gcloud storage buckets remove-iam-policy-binding gs://$BUCKET --member=serviceAccount:$ACCOUNT --role=roles/storage.objectUser --format=none
gcloud projects remove-iam-policy-binding $PROJECT --member=serviceAccount:$ACCOUNT --role=projects/$PROJECT/roles/$ROLE --condition=None --format=none
gcloud iam service-accounts delete $ACCOUNT --project=$PROJECT --quiet
gcloud iam roles delete $ROLE --project=$PROJECT --quiet
gh secret delete DDP_PROJECT --repo=$REPOSITORY
gh secret delete DDP_BUCKET --repo=$REPOSITORY
gh secret delete DDP_WIF_PROVIDER --repo=$REPOSITORY
gh secret delete DDP_SERVICE_ACCOUNT --repo=$REPOSITORY
COMMANDS
}

look() {    # look <thing> <a command that only reads it>: true with the answer in $got; false when the thing is not there. When the
            # command fails for another reason, a line says that nobody knows: such a thing never counts as gone
    thing=$1; shift
    got=$("$@" 2>/dev/null) && return 0
    why=$("$@" 2>&1 >/dev/null) || :
    case $why in (*NOT_FOUND*) return 1 ;; esac
    echo "$thing: cannot be read (${why%%$LF*})"
    return 1
}
one() {     # a line for the thing of the last look. $got = its description, a tab, its state
    whose=$(printf %s "${got%%$TAB*}" | tr A-Z a-z)
    case ${got#*$TAB} in (DELETED | True) state=DELETED ;; (*) state="is there" ;; esac
    [ "$whose" = "$(printf %s "$MARK $REPOSITORY" | tr A-Z a-z)" ] || state="$state, not made for $REPOSITORY; description: '${got%%$TAB*}'"
    echo "$thing ($state)"
}
there() {   # a line for each thing of --go that is there. "(DELETED)": it is gone, and its name is not free yet
    if look "identity pool $NAME" gcloud iam workload-identity-pools describe "$NAME" $POOL --format='value(description,state)'; then one; fi
    if look "service account $NAME" gcloud iam service-accounts describe "$ACCOUNT" --project="$PROJECT" --format='value(description)'; then one; fi
    if look "role $ROLE" gcloud iam roles describe "$ROLE" --project="$PROJECT" --format='value(description,deleted)'; then one; fi
    if look "the secrets of $REPOSITORY" gh secret list --repo="$REPOSITORY"; then
        printf '%s\n' "$got" | cut -f1 | grep -E '^DDP_(PROJECT|BUCKET|WIF_PROVIDER|SERVICE_ACCOUNT)$' | sed 's/^/secret /' || :
    fi
}
rights() {  # a line for each right that the account still has; a deleted account keeps them
    for where in "projects get-iam-policy $PROJECT" "storage buckets get-iam-policy gs://$BUCKET"; do
        if look "the rights in ${where##* }" gcloud $where --format=json; then
            case $got in
            (*"serviceAccount:$ACCOUNT"*) echo "a right of $ACCOUNT in ${where##* }" ;;
            (*etag*) ;;
            (*) echo "$thing: cannot be read (no answer)" ;;
            esac
        fi
    done
}

run() {     # run <options of sh> <commands>: each is shown before it runs, and none can wait for an answer
    file=$(mktemp)
    printf '%s\n' "$2" > "$file"
    sh "$1" "$file" < /dev/null && code=0 || code=$?
    rm -f "$file"
    return "$code"
}

case ${1:-} in
'')
    printf '# sign_in.sh --go runs these commands. They need these services in the project; they are not turned on here:\n'
    printf '#   gcloud services enable %s --project=%s\n\n%s\n\n' "$SERVICES" "$PROJECT" "$(make_it)"
    printf '# sign_in.sh --undo runs these. First it reads the descriptions: it stops if the pool, the account or the role was not\n'
    printf '# made for this repository.\n%s\n' "$(undo_it)"
    ;;
--go)
    on=$(gcloud services list --enabled --project="$PROJECT" --format='value(config.name)')
    for service in $SERVICES; do
        printf '%s\n' "$on" | grep -Fqx "$service" || stop "the service $service is off; nothing was changed. Turn it on: gcloud services enable $SERVICES --project=$PROJECT"
    done
    found=$(there)
    case $found in
    ('') ;;
    (*'cannot be read'*) stop "I could not look, so nothing was changed.$LF$found${LF}$AGAIN" ;;
    (*) stop "nothing was changed: this is there already.$LF$found${LF}Use another NAME. The secrets have fixed names: a repository can have one sign-in." ;;
    esac
    run -eux "$(make_it)" || { echo "sign_in.sh: stopped half-way. --undo takes back what was made." >&2; exit 1; }
    echo "Done. $REPOSITORY/.github/workflows/$WORKFLOW on main can now start phones in $PROJECT. --undo takes it back."
    ;;
--undo)
    found=$(there | grep -E '^(identity pool|service account|role) ') || :
    case $found in
    ('') stop "nothing was changed: there is no pool, account or role with the name $NAME in $PROJECT, so --go made nothing there" ;;
    (*'cannot be read'*) stop "I could not look, so nothing was taken back: whoever could sign in still can.$LF$found${LF}$AGAIN" ;;
    (*'not made for'*) stop "nothing was changed: not all of this was made for $REPOSITORY.$LF$found" ;;
    esac
    run -ux "$(undo_it)" || :
    left=$({ there; rights; } | grep -v '(DELETED)') || :
    [ -z "$left" ] || { printf 'sign_in.sh: this is still there, or I could not look; see the messages above:\n%s\n' "$left" >&2; exit 1; }
    echo "Nothing of it is left. Take $WORKFLOW out of the repository too: without the sign-in it fails every day."
    ;;
*) stop "unknown option $1 (none, --go or --undo)" ;;
esac
