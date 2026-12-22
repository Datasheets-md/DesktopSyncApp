# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io/),
certificate by [SignPath Foundation](https://signpath.org/).

## What is signed

`dsmd-setup-<version>.exe`, the Windows installer, built from this repository by
`.github/workflows/installer.yml` on GitHub-hosted runners. Only artifacts built
from this repository's source are signed; nothing built elsewhere or by hand.

## Team

- Committers and reviewers: [members of the Datasheets-md organization](https://github.com/orgs/Datasheets-md/people)
  with write access to this repository
- Approvers: Dennis Yaskevich

Every signing request is approved by an approver. All team members use
multi-factor authentication on GitHub and SignPath.

## Privacy

This program does not transfer any information to other networked systems
unless the user asks it to, except for the release check described in
[README.md](README.md#privacy). Data goes only to the datasheets.md server the
user signs in to, under the [datasheets.md privacy policy](https://datasheets.md/privacy).
