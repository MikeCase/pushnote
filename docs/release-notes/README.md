# Release notes

One file per release tag: `docs/release-notes/vX.Y.Z.md`. The release workflow uses
this file as the GitHub/Forgejo release body instead of GitHub's auto-generated
changelog, and fails early if it is missing.

Keep them short and human — what changed for someone using the app, not a commit
list. Fixes are batched on `main` and a release is cut when the batch is
worthwhile (not per commit); a patch release is for something urgent or
user-facing that can't wait. A handful of bullets is usually enough:

- Lead with the thing that matters most.
- Group by what the user notices (Highlights / Fixes / Updating).
- Mention the upgrade path (Windows auto-update / Linux deb).
- Skip internal refactors unless they change behavior.

To refresh the notes on an already published GitHub release:

```sh
gh release edit vX.Y.Z --repo MikeCase/pushnote --notes-file docs/release-notes/vX.Y.Z.md
```
