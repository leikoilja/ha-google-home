# Contributing

## Ask a question

For help with setup or usage, search the [issues](https://github.com/leikoilja/ha-google-home/issues?q=is%3Aissue). If nobody has asked yet, open an issue with the [Question form](https://github.com/leikoilja/ha-google-home/issues/new?template=question.yml).

## Report a bug or suggest a feature

[Open an issue](https://github.com/leikoilja/ha-google-home/issues/new/choose). The bug report form requires what happened, the steps to reproduce it, and the integration and Home Assistant versions. Fill in its other fields too: the [diagnostics file](troubleshooting.md#download-diagnostics), the **Google Home** section of [System information](troubleshooting.md#check-system-information) and [debug logs](troubleshooting.md#collect-debug-logs). Versions 1.16.0 and earlier have neither the diagnostics file nor that section.

## Translate the integration

The integration's setup screens, options, entity names and action descriptions follow your Home Assistant language. Text that isn't translated yet is shown in English.

Translations are files in [`custom_components/google_home/translations`](https://github.com/leikoilja/ha-google-home/tree/master/custom_components/google_home/translations). You can edit them on GitHub in your browser:

- **To fix a translation**, open your language's file, select the pencil icon, and make your changes.
- **To add a language**, open [`en.json`](https://github.com/leikoilja/ha-google-home/blob/master/custom_components/google_home/translations/en.json), copy its contents, then [create a new file](https://github.com/leikoilja/ha-google-home/new/master/custom_components/google_home/translations) and paste them. Name the file using a code from [Home Assistant's language list](https://github.com/home-assistant/core/blob/2026.12.0/homeassistant/generated/languages.py), such as `de.json` for German or `pt-BR.json` for Brazilian Portuguese, and translate the text.

Translate only the text after each colon. Keep the keys before the colons and anything in curly brackets, such as `{docs_url}`, unchanged. Home Assistant fills those in.

When you save, GitHub creates a copy of the repository under your account and offers to open a pull request.

You can submit a partial translation. Remove entries you have not translated: copied English text will not follow later changes to the English source, and the coverage table counts it as translated. To see how many strings your file is missing, open **Details** next to the **Translations** check on your pull request, then select **Summary**. If the check shows as awaiting approval, a maintainer needs to [approve the run](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks) first.

Keep placeholders in their original form: `{docs_url}` is allowed, but `{docs_url!r}` and `{{docs_url}}` are rejected. Added formatting inside the braces is also rejected. Don't use curly brackets except around placeholders. Don't put a Latin letter (A–Z or a–z) or `/` directly after `<`. Quotation marks around a placeholder are fine, such as `“{device}”`, `„{device}“` or `«{device}»`. Use `’` instead of a straight apostrophe before `{`, `}`, `<` or `>`, as in `l’{device}`. Don't double apostrophes: write `L'aide`, not `L''aide`.

Home Assistant shows a link placeholder such as `{docs_url}` as a link, and text right after it, such as a word or a full-width full stop, can become part of that link. Follow the placeholder with a space or a line break, or end the text with it. These characters can safely come right after the placeholder, before that space, line break or end: `.` `,` `:` `;` `!` `?` `'` `"` `)` `*` `_` `~`, such as a full stop or a closing `**`. You can also rephrase, or write a Markdown link with only the placeholder inside the parentheses, such as `[documentation]({docs_url})`.

## Develop

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). Fork the repository, create a branch from `master`, and install the dependencies:

```shell
uv sync
```

Or open the repository in its [dev container](https://containers.dev/), in Visual Studio Code or GitHub Codespaces, which has uv and the dependencies installed.

### How the integration works

The code is in [`custom_components/google_home`](https://github.com/leikoilja/ha-google-home/tree/master/custom_components/google_home). `__init__.py` sets up the config entry: it creates the account's client and coordinator, starts the mDNS browser and adds the entity platforms. The client's requests to Google are in `account.py`, and those to each device in `api.py`. `api.py` sends the requests that need a device's token: for its alarms, timers and settings, and to delete alarms and timers or reboot it. `device_info.py` asks for its info, firmware and Wi-Fi, which need no token, and `bluetooth.py` starts the speakers' Bluetooth scans and reads their results. All three send their requests with the [ghome-local-api](https://github.com/KapJI/ghome-local-api) library. When to ask, and what to do with the answers, stays in the integration. Setup, in `config_flow.py`, signs in with a client of its own and saves the master token in the config entry.

- A stacked box means there are several, such as one for each device.
- A two-way arrow carries information both ways, such as a request and its answer. A one-way arrow hands something over, and a dotted arrow finds the devices on your network.
- The blue parts are built on Home Assistant's config entries, entity platforms, actions, repairs, diagnostics and system health. The coordinators are its `DataUpdateCoordinator`s.

```mermaid
flowchart LR
    key["<div style='white-space:nowrap;color:inherit'><span style='display:inline-block;width:0.8em;height:0.8em;vertical-align:-0.1em;margin-right:0.4em;border:2px solid rgb(30,136,229)'></span>Used by Home Assistant<span style='display:inline-block;width:2.5em'></span><span style='display:inline-block;width:0.8em;height:0.8em;vertical-align:-0.1em;margin-right:0.4em;border:2px solid rgb(239,108,0)'></span>Integration internals<span style='display:inline-block;width:2.5em'></span><span style='display:inline-block;width:0.8em;height:0.8em;vertical-align:-0.1em;margin-right:0.4em;border:2px dashed rgb(158,158,158)'></span>Outside Home Assistant</div>"]
    style key fill:none,stroke:none
```

```mermaid
flowchart TB
    subgraph google["Google's servers, through glocaltokens"]
        signin@{ shape: cloud, label: "<b>Google<br>sign-in</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>gpsoauth</span>" }
        foyer@{ shape: cloud, label: "<b>Google Home Foyer API</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>gRPC</span>" }
    end

    flows["<b>Setup and options</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>config_flow.py</span>"]
    client["<b>Account client</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>account.py, api.py</span>"]
    mdns["<b>mDNS browser</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>mdns.py</span>"]
    account["<b>Account coordinator</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>coordinator.py</span>"]
    actions["<b>Actions</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>sensor.py</span>"]
    support["<b>Repairs, diagnostics,<br>System information</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>__init__.py, repairs.py,<br>diagnostics.py, system_health.py</span>"]
    subgraph devcol[" "]
        devices@{ shape: procs, label: "<b>Device coordinators</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>coordinator.py, api.py</span>" }
        entities@{ shape: procs, label: "<b>Entities</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>entity.py and a file per platform</span>" }
        devices <-- "state, changes" --> entities
    end
    subgraph btcol[" "]
        bluetooth["<b>Bluetooth coordinator</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>__init__.py, bluetooth.py</span>"]
        trackers@{ shape: procs, label: "<b>Device trackers</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>device_tracker.py</span>" }
        bluetooth -- "home or away" --> trackers
    end
    speakers@{ shape: procs, label: "<b>Speakers and displays</b><br><span style='font-size:0.85em;opacity:0.7;color:inherit'>local API, HTTPS port 8443</span>" }

    signin <-- "master and access tokens" --> client
    foyer <-- "home graph" --> client
    google ~~~ flows
    flows <-- "sign-in, homes,<br>config entry" --> client
    flows ~~~ account
    account -- "sign in again" --> flows
    mdns -- "addresses" --> client
    client -- "device list" --> account
    client -- "state" --> support
    account -- "adds and removes" --> devices
    actions -- "delete, reboot, refresh" --> devices
    mdns <-. "Cast devices" .-> speakers
    client <-. "known hosts,<br>with ghome-local-api" .-> speakers
    devices <-- "alarms, timers, settings,<br>firmware and Wi-Fi,<br>with ghome-local-api" --> speakers
    account -- "device list" --> bluetooth
    flows -- "devices to track" --> bluetooth
    bluetooth <-- "scans,<br>with ghome-local-api" --> speakers

    classDef ha stroke:#1e88e5,stroke-width:2px
    classDef own stroke:#ef6c00,stroke-width:2px
    classDef outside stroke:#9e9e9e,stroke-width:2px,stroke-dasharray:5 3
    class flows,actions,support,entities,trackers ha
    class client,mdns,account,devices,bluetooth own
    class signin,foyer,speakers outside
    style google stroke:#9e9e9e,stroke-dasharray:5 3
    style devcol fill:none,stroke:none
    style btcol fill:none,stroke:none
```

- **Google's device list:** [glocaltokens](https://github.com/leikoilja/glocaltokens) signs in with the saved master token and gets the home graph over gRPC: the device list, with each device's local token and home. Devices in [homes you deselect](configuration.md#choose-homes) are left out. The account coordinator updates at the [update interval](configuration.md#change-the-update-interval) in the options, but Google's list is fetched only every 20 minutes, and sooner when mDNS finds a Cast device that the list lacks or a device rejects its token. While the list is unknown, the wait before the next fetch grows with each failure.
- **Addresses:** Google's list has none. mDNS gives them, and known hosts fill in the devices that mDNS doesn't find: each known host is asked for its info, which has its device's ID.
- **Devices:** each device's coordinator asks the device's local API with its token, at the update interval and more often around an alarm's or timer's fire time. It asks for the firmware and Wi-Fi every 20 minutes, without the token.
- **Bluetooth:** while Bluetooth tracking is on and has devices to track, a coordinator asks the speakers to scan every 30 seconds, and reads each scan's results at the next update. While a speaker [shares tags or phones with Bermuda](bluetooth.md#show-a-tags-room-with-bermuda-experimental), a background loop runs scans of 2 seconds with it instead, and `bermuda.py` shows each result to Home Assistant's Bluetooth integration as a scanner's.

### Try your changes

```shell
script/develop
```

This starts Home Assistant at <http://localhost:8123> with the integration available and its debug logging turned on. It uses [`config/configuration.yaml`](https://github.com/leikoilja/ha-google-home/blob/master/config/configuration.yaml); everything else Home Assistant writes to `config/` is ignored by git.

The integration isn't set up yet. On the first start, create a Home Assistant user, then [add the integration](installation.md#add-the-integration) and sign in, as in a normal install. Home Assistant keeps the user and the integration in `config/`, so you do this once.

To test with real speakers, Home Assistant must reach them on your network over HTTPS port 8443:

- **GitHub Codespaces** runs in the cloud and can't reach them. Use a local checkout or dev container instead.
- **A local dev container** may not receive mDNS from your network. If your speakers then have only a device sensor, a reboot button, an update sensor, and disabled Wi-Fi and uptime sensors, all unavailable, add the speakers as [known hosts](configuration.md#add-devices-on-another-network).

### Run the checks

Run the tests:

```shell
uv run pytest
```

Some tests run the integration inside Home Assistant, with fixtures from Home Assistant's [pytest-homeassistant](https://github.com/home-assistant/core/tree/dev/packages/pytest-homeassistant). Each Home Assistant release publishes it with the same version, and it requires that exact `homeassistant`; see [Update Home Assistant](#update-home-assistant). The tests' shared fixtures are in [`tests/conftest.py`](https://github.com/leikoilja/ha-google-home/blob/master/tests/conftest.py), such as `google`, which fakes Google's device list, and `replies`, which answers the requests to each speaker. Tests marked `virtual_time` run many minutes of Home Assistant's own scheduling in a few seconds, on the event loop in `tests/virtual_time.py`.

If you change an entity's name, state, attributes or registry entry, or the diagnostics file, on purpose, update the snapshots with `uv run pytest --snapshot-update`, and review the changes under `tests/snapshots/` before you commit. Entity icons are in `icons.json`, which the snapshots don't cover: if you change one, update the expected icons in `tests/test_setup.py`.

Every file in `custom_components/google_home` needs 90% or more branch coverage, which counts the lines the tests run and whether they take each way through every `if` statement and loop. To check, run the tests with coverage, then the same check CI runs:

```shell
uv run pytest --cov
script/check_coverage
```

The first command lists each file's coverage and the lines the tests miss; `176->178` means the tests never go from line 176 to line 178, and `283->exit` that they never leave the function from line 283. The second prints each file's coverage and names each one below 90%. CI adds the table to the workflow summary: open **Details** next to the **Pre-commit** check on your pull request, then select **Summary**. If your change adds code that no test reaches, add a test that checks what the code does, not one that only runs it.

If you add or change a feature, update `en.json`; you do not need to translate it into other languages. Missing strings and keys that became obsolete do not block your PR. Newly added translation keys must exist in English. If the **Translations** check reports “Check for a mistyped key”, correct any spelling mistake or remove the entry if its English key was removed. Placeholder-name mismatches block new or edited text; in text that is unchanged since the base revision, they only warn, and Home Assistant uses English for it.

Every translation file must contain valid JSON encoded as UTF-8 without a byte order mark (BOM), with unique keys, non-empty string values and the [placeholder syntax described above](#translate-the-integration). CI rejects errors in these rules even in files your PR does not change; the `check json` hook catches duplicate keys.

To check your branch locally, fetch the project's `master` branch and compare with its common ancestor. This uses the project's repository even when `origin` points to your fork:

```shell
git fetch https://github.com/leikoilja/ha-google-home.git master
uv run python script/check_translations.py --base-ref "$(git merge-base HEAD FETCH_HEAD)"
```

The command reports translation coverage and identifies errors by file and key. Omit `--base-ref` and its value to treat all placeholder-name mismatches and unknown keys as errors.

CI adds translation coverage and all diagnostics to the workflow summary. These checks cannot judge the accuracy or naturalness of the wording.

[prek](https://prek.j178.dev/) runs the linters and formatters, including [ruff](https://docs.astral.sh/ruff/) and [dprint](https://dprint.dev/). Run them on all files:

```shell
uvx prek run --all-files
```

The formatters and some linters fix files in place, so review their changes and stage them. prek gives most hooks only the files git tracks, so `git add` a new file before you run it.

To run them on every commit, install the git hook once:

```shell
uvx prek install
```

### Keep the quality scale up to date

[`quality_scale.yaml`](https://github.com/leikoilja/ha-google-home/blob/master/custom_components/google_home/quality_scale.yaml) records each rule of Home Assistant's [integration quality scale](https://contributors.home-assistant.io/core/quality-scale/) as done or exempt, with the reason for each exemption. Changes must keep meeting the rules marked done, and update the file when they affect a rule: adding a trigger, for example, makes `docs-triggers` apply, so document the trigger and mark the rule done.

Hassfest skips this file for custom integrations, even when you run it yourself, so the **Pre-commit** check on your pull request runs it through Home Assistant's quality scale code instead. To run the check locally:

```shell
uv run python script/check_quality_scale.py
```

The script downloads Home Assistant's source code from GitHub (about 34 MB), at the version `pyproject.toml` pins, and checks that:

- The file lists every rule of that version, in the order of Home Assistant's [list of rules](https://github.com/home-assistant/core/blob/dev/script/hassfest/quality_scale.py), and nothing else. The order is the script's own check.
- Each rule is done, or exempt with a comment. None is `todo`, which Home Assistant allows but the script doesn't.
- The rules marked done pass Home Assistant's validators. Only a few rules have one, such as `config-flow` and `runtime-data`, so for the rest the check can't confirm that the integration meets them.

If the check reports `required key not provided` for a rule after you bump `homeassistant`, that version added the rule. Read the rule, meet it or decide why it doesn't apply, and add it in Home Assistant's order as done or exempt.

The `strict-typing` validator first looks for the integration on Home Assistant's own `.strict-typing` list, which a custom integration can't join. The mypy check in prek runs in strict mode, so the script adds the integration to its downloaded copy of the list. The validator then checks that each requirement in `manifest.json` ships type hints, in a `py.typed` file or a `types-` package, and fails for one that doesn't. It checks the installed version, so every requirement must also be in `pyproject.toml`.

After the file passes, the script checks copies of it with one mistake each:

- A rule marked `todo`.
- A missing rule.
- Two rules out of order.
- An exemption without a comment.
- A key outside `rules`.
- `config-flow` marked done while its manifest flag is false.
- A requirement without type hints, from a stand-in package the script creates.

If it accepts any of them, it fails with "Self-check: the check accepted" and the copies it accepted. After a bump, that means Home Assistant's checks changed, and the script needs updating.

### Edit the docs

The docs are in `docs/` and built with [Zensical](https://zensical.org/). Preview them at <http://localhost:8000> while you edit:

```shell
uv run --only-group docs zensical serve
```

Before you push, build the site as CI does. It fails on warnings, such as a link to a page or heading that doesn't exist:

```shell
uv run --only-group docs zensical build --clean --strict
```

### Where the docs are published

- [ha-google-home.pages.dev](https://ha-google-home.pages.dev/) shows the docs of the latest stable release. They're built from the release's tag when it's published, so if you have an older version installed, they may describe features it doesn't have.
- [next.ha-google-home.pages.dev](https://next.ha-google-home.pages.dev/) shows the docs on `master`, including changes that aren't released yet. It's updated after each change to the docs on `master`. A banner on every page says the version is unreleased, and search engines are asked not to index the site.
- A pull request that changes the rendered docs gets a preview, built like next.ha-google-home.pages.dev. A comment on the pull request links to it; see [Review a docs preview](#review-a-docs-preview).

A docs change merged to `master` therefore reaches ha-google-home.pages.dev with the next release. Maintainers can publish a fix to the released docs sooner; see [Fix the released docs without a release](#fix-the-released-docs-without-a-release).

### Review a docs preview

The preview marks what the pull request changes in the main content of each page. Added text is green and removed text is red. A dashed outline marks a changed link address or changed formatting.

To list the changed and new pages, select the number of pages in the header, such as **3 pages**. To see the pages as they'll be published, turn off the switch to its left. On a wide screen, the switch is labeled **Changes**, and the arrows to its left go to the previous and next change on the page.

Some changes have no marks:

- A new page is in the list, but its text isn't colored.
- A removed page isn't in the list.
- Changes to the menu or styles, and images replaced under the same file name, aren't marked or listed.

If the header doesn't show a number of pages, either there are no changes that would be listed, or the preview couldn't be compared with `master`. If it couldn't be compared, the **Build site** check still passes and you get the preview without marks. To find out which, open **Details** next to the check, then select **Summary**: a warning there says that the preview does not mark the changes.

### Open a pull request

Push your branch to your fork and open a pull request against `master`. Its title becomes a line in the release notes, so say what the change does for users, such as "Reject translated text that would become part of a link". In the description, say what was wrong or what the change adds, and how you tested it. Pull requests are squash-merged, and the commit on `master` keeps your commit messages, so describe your changes in them too.

The pull request runs these checks. On your first pull request, they may wait for a maintainer to approve the run.

- **Pre-commit:** prek, the [quality scale check](#keep-the-quality-scale-up-to-date), the tests and the coverage check. If your pull request changes `.github/actions/build-docs/`, the check first uses that action to build the docs for both ha-google-home.pages.dev and next.ha-google-home.pages.dev.
- **Translations:** the translation check.
- **HACS** and **Hassfest:** repository validation using `hacs/action` and Home Assistant's integration validator. The HACS action still checks repository metadata for this project, including `hacs.json`, which the Marketplace also reads. Both checks use images that change upstream, so a new rule can fail them without your change causing it.
- **Build site:** the docs build, when your pull request changes `docs/`, `overrides/`, `zensical.toml`, `pyproject.toml`, `uv.lock`, `.github/actions/build-docs/`, or the `build-docs.yml` or `preview-docs.yml` workflow in `.github/workflows/`.

To run the Pre-commit check's steps yourself, in its order, apart from its docs builds:

```shell
uvx prek run --all-files
uv run python script/check_quality_scale.py
uv run pytest --cov
script/check_coverage
```

The commands for the translation check and the docs build are in [Run the checks](#run-the-checks) and [Edit the docs](#edit-the-docs). HACS, Hassfest and the Pre-commit check's docs builds run on GitHub.

The pull request also shows the **Coverage** status, with the tests' total coverage, and **Translation coverage**, with how many translations are complete.

### Update Home Assistant

The tests and the quality scale check use the Home Assistant version that `pyproject.toml` pins. Dependabot leaves it alone, so update it by hand:

1. Set `homeassistant` and `pytest-homeassistant` in `pyproject.toml` to the same version, and run `uv lock`. It fails if the versions differ.
2. Set `habluetooth` in `pyproject.toml` to the version in the `manifest.json` of that Home Assistant's [Bluetooth integration](https://github.com/home-assistant/core/blob/dev/homeassistant/components/bluetooth/manifest.json), and run `uv lock` again.
3. Update the ruff rules in `pyproject.toml` to match Home Assistant's `pyproject.toml` at that version. Keep the rules listed under `# Beyond Home Assistant core`.
4. Change the version in the link to [Home Assistant's language list](#translate-the-integration).
5. Run the tests and checks. The [quality scale check](#keep-the-quality-scale-up-to-date) reports rules the new version added, and the snapshots may need updating.
6. Set the minimum version in `hacs.json` and under [Before you start](installation.md#before-you-start) to match. For a beta, use its stable version, such as 2026.12.0 for 2026.12.0b4. The Marketplace reads `hacs.json` at the version it installs, including `master`, and each release sets it to the pinned version; see [Publish a release](#publish-a-release).
7. Set `MIN_HA_VERSION` in `const.py` to the pinned version's year and month, such as `(2026, 12)`, and update the versions in `tests/test_unsupported_ha.py`. On an older Home Assistant, the integration then refuses to set up and says why in **Repairs**, also when it was installed by hand. It accepts every beta of that release, so check that its first beta has the changes the integration needs. The tests fail until `hacs.json`, [Before you start](installation.md#before-you-start) and `MIN_HA_VERSION` match the pinned version's year and month.

### Publish a release

To publish the draft that Release Drafter keeps up to date, run the **Publish new release** workflow on GitHub. The workflow:

1. Commits the release's version in `manifest.json` and the minimum Home Assistant version in `hacs.json` to `master`, as **Release v1.2.3**. The minimum is the `homeassistant` version that `pyproject.toml` pins, so pin a stable release before you publish. This commit also sets `zip_release` and `filename` in `hacs.json`. A second commit removes them again, so installs of `master` keep using the source code.
2. Builds `google_home.zip` from the release commit, with the integration's files at its root, and attaches it to the draft.
3. Downloads the attached zip and checks that its `manifest.json` has the release's version.
4. Publishes the release, with its tag on the release commit.

Publishing the release also runs the **Release docs** workflow, which builds the docs from the release's tag and publishes them to [ha-google-home.pages.dev](https://ha-google-home.pages.dev/). Publishing a pre-release doesn't change the site, but turning a pre-release into a full release does.

The Marketplace installs a release from its `google_home.zip`, and GitHub counts its downloads. A release whose zip is missing can't be installed, so the workflow publishes only after the check passes. Don't publish the draft by hand: the release would keep the previous version in `manifest.json` and have no zip.

If the workflow stops, fix the cause and run it again. If nothing has been merged since, it reuses the release commit; otherwise it commits the release again, on top of what was merged. If the release's tag already exists on another commit, the workflow stops before changing the draft, because GitHub would publish the release on that commit. Delete the tag if it's wrong, then run the workflow again.

If a published release's zip is missing or wrong, publish a new patch version with the corrected package. GitHub locks the assets of an immutable release at publication.

### Fix the released docs without a release

The docs on `master` are published to [next.ha-google-home.pages.dev](https://next.ha-google-home.pages.dev/). To correct the docs of the latest release on ha-google-home.pages.dev before the next release:

1. Merge the fix to `master` as usual.
2. Create a branch named `docs/<tag>` from the latest release's tag, for example `docs/v1.17.0` from `v1.17.0`. The branch may change only files under `docs/`. If the branch already exists from an earlier fix, add to it instead.
3. For each commit whose docs fix applies to that release, copy only its changes under `docs/`. Most commits also change code or tests, so leave those out:

    ```shell
    git cherry-pick --no-commit <commit>
    git restore --source=HEAD --staged --worktree -- . ':!docs/'
    git commit -C <commit>
    ```

4. Push the branch to this repository.
5. Open **Actions** > **Release docs** > **Run workflow**, keep **Use workflow from** set to `master`, and enter `docs/v1.17.0` as the ref.

The workflow refuses any other ref, including `master`. It also refuses a branch that doesn't contain the release's tag or that changes files outside `docs/`. A fix that also needs a change to `zensical.toml`, such as a new page or a navigation change, has to wait for the next release.

To publish the same docs again, for example after a failed run, run the workflow with the same ref. Entering just the tag, such as `v1.17.0`, publishes the release's docs without the fixes on its `docs/<tag>` branch. Entering an older release's tag, or publishing a release of an older version, replaces the site with that version's docs.

## License

The project is under the [MIT License](https://github.com/leikoilja/ha-google-home/blob/master/LICENSE). When you submit a change, it is understood to be under the same license.
