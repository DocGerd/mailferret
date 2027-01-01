"""Test-only operations: the least that drives each ``WriteScope`` shape through the engine."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from mailferret.query.search import summaries


def move_request(uids: tuple[int, ...] = (1, 2), target: str = "Archive") -> tuple[Any, ...]:
    return ("INBOX", uids, target)


def operations(w: SimpleNamespace) -> dict[str, Any]:
    api, folders, grammar = w.api, w.folders, w.grammar

    @dataclass(frozen=True, kw_only=True)
    class MovePlan(api.Plan):  # type: ignore[name-defined,misc]
        source_validity: int
        target_validity: int

    class Move:
        """``request``: source, UIDs, target (display names)."""

        name = "move"

        def plan(self, session: Any, request: Any, policy: Any, deadline: Any) -> Any:
            source, uids, target = request
            view = folders.load_view(session, policy)
            source, target = view.find(source), view.find(target)
            view.check(source, "source", self.name)
            view.check(target, "target", self.name)
            session.examine(source)
            hits, _ = summaries(session, list(uids), policy.limits, deadline)
            source_validity = folders.folder_status(session, source, ["UIDVALIDITY"])
            target_validity = folders.folder_status(session, target, ["UIDVALIDITY"])
            return MovePlan(
                policy=policy,
                view=view,
                folders=(api.FolderRef("source", source), api.FolderRef("target", target)),
                count=len(uids),
                uids=tuple(uids),
                uidvalidity=source_validity["UIDVALIDITY"],
                method="move" if session.capabilities.move else "copy_delete",
                messages=tuple(
                    api.PreviewMessage(
                        h.uid,
                        h.internal_date.isoformat() if h.internal_date else None,
                        h.size,
                        h.subject,
                        ", ".join(h.sender),
                    )
                    for h in hits
                ),
                source_validity=source_validity["UIDVALIDITY"],
                target_validity=target_validity["UIDVALIDITY"],
            )

        def scope(self, plan: Any) -> Any:
            make = (
                grammar.WriteScope.move if plan.method == "move" else grammar.WriteScope.copy_delete
            )
            source, target = (f.name for f in plan.folders)
            return make(source, target, plan.uids, target_uidvalidity=plan.target_validity)

        def recheck(self, session: Any, plan: Any) -> None:
            view = folders.load_view(session, plan.policy)
            source, target = (f.name for f in plan.folders)
            if source not in view.entries or target not in view.entries:
                raise api.WriteError("not_found")
            status = folders.folder_status(session, target, ["UIDVALIDITY"])
            selected = session.select_source()
            if not selected.writable:
                raise api.WriteError("refused", "the source is read-only")
            found = session.search(["UID", ",".join(map(str, plan.uids))])
            if (
                status["UIDVALIDITY"] != plan.target_validity
                or selected.uidvalidity != plan.source_validity
                or sorted(found) != sorted(plan.uids)
                or session.capabilities.move != (plan.method == "move")
            ):
                raise api.WriteError("state_changed")
            view.check(source, "source", self.name)
            view.check(target, "target", self.name)

        def apply(self, run: Any, plan: Any) -> Any:
            copied: Any = None
            moving = plan.method == "move"
            for index, step in enumerate(run.session.scope.steps):
                sent = run.send(step)
                if index == 0:
                    copied = sent.copied
                    if not moving and set(copied or ()) != set(plan.uids):
                        break
                if sent.status != "ok":
                    break
            if run.lost:
                return api.Outcome("unknown")
            left = set(run.session.search(["UID", ",".join(map(str, plan.uids))]))
            target = plan.folders[1].name
            messages = tuple(
                api.MessageState(
                    uid,
                    "in_source" if uid in left else "moved",
                    target if copied and uid in copied else None,
                    plan.target_validity if copied and uid in copied else None,
                    copied.get(uid) if copied else None,
                )
                for uid in plan.uids
            )
            if not left:
                kind = "done"
            else:
                kind = "not_done" if len(left) == len(plan.uids) and moving else "partial"
            return api.Outcome(kind, messages)

    class Create:
        """``request``: the full name of every missing level, top first."""

        name = "create_folder"

        def plan(self, session: Any, request: Any, policy: Any, deadline: Any) -> Any:
            view = folders.load_view(session, policy)
            for level in request:
                view.check_new(level)
            return api.Plan(
                policy=policy,
                view=view,
                folders=tuple(api.FolderRef("create", level) for level in request),
                count=len(request),
            )

        def scope(self, plan: Any) -> Any:
            return grammar.WriteScope.create([f.name for f in plan.folders])

        def recheck(self, session: Any, plan: Any) -> None:
            view = folders.load_view(session, plan.policy)
            if any(f.name in view.entries for f in plan.folders):
                raise api.WriteError("state_changed")

        def apply(self, run: Any, plan: Any) -> Any:
            for step in run.session.scope.steps:
                run.send(step)
            return api.Outcome("done")

    @dataclass(frozen=True, kw_only=True)
    class RenamePlan(api.Plan):  # type: ignore[name-defined,misc]
        validities: tuple[int, ...]
        subscribed: tuple[str, ...]

    def bound(session: Any, names: Any) -> tuple[tuple[int, ...], tuple[str, ...]]:
        """The UIDVALIDITY of each folder and which of them are subscribed."""
        validities = tuple(
            folders.folder_status(session, n, ["UIDVALIDITY"])["UIDVALIDITY"] for n in names
        )
        listed = {row[2] for row in session.list_subscribed()}
        return validities, tuple(n for n in names if n in listed)

    class Rename:
        """``request``: the folder's display name and the full new server name."""

        name = "rename_folder"

        def plan(self, session: Any, request: Any, policy: Any, deadline: Any) -> Any:
            view = folders.load_view(session, policy)
            source, target = view.find(request[0]), request[1]
            names = folders.affected_folders(view, source, policy.max_rename_folders)
            delimiter = view.entries[source].delimiter
            same = source.rpartition(delimiter)[0] == target.rpartition(delimiter)[0]
            validities, subscribed = bound(session, names)
            return RenamePlan(
                policy=policy,
                view=view,
                folders=tuple(
                    api.FolderRef("rename", n, new_name=target + n[len(source) :]) for n in names
                ),
                count=len(names),
                method="in_place" if same else "new_parent",
                validities=validities,
                subscribed=subscribed,
            )

        def scope(self, plan: Any) -> Any:
            first = plan.folders[0]
            return grammar.WriteScope.rename(first.name, first.new_name, plan.subscribed)

        def recheck(self, session: Any, plan: Any) -> None:
            names = tuple(f.name for f in plan.folders)
            now = bound(session, names)
            view = folders.load_view(session, plan.policy)
            affected = folders.affected_folders(view, names[0], plan.policy.max_rename_folders)
            if now != (plan.validities, plan.subscribed) or affected != names:
                raise api.WriteError("state_changed")

        def apply(self, run: Any, plan: Any) -> Any:
            rename, *subscriptions = run.session.scope.steps
            run.send(rename)
            if run.lost:
                return api.Outcome("unknown")
            listed = folders.load_view(run.session, plan.policy).entries
            states = tuple(
                api.FolderState(
                    f.name,
                    "renamed" if f.new_name in listed and f.name not in listed else "not_renamed",
                    f.new_name,
                )
                for f in plan.folders
            )
            if any(state.state != "renamed" for state in states):
                return api.Outcome("not_done", folders=states)
            for step in subscriptions:
                run.send(step)
            return api.Outcome("done", folders=states)

    class Delete:
        """``request``: the folder's display name."""

        name = "delete_folder"

        def plan(self, session: Any, request: Any, policy: Any, deadline: Any) -> Any:
            view = folders.load_view(session, policy)
            name = view.find(request)
            view.check(name, "delete", self.name)
            folders.folder_status(session, name, ["MESSAGES"])
            return api.Plan(
                policy=policy, view=view, folders=(api.FolderRef("delete", name),), count=0
            )

        def scope(self, plan: Any) -> Any:
            return grammar.WriteScope.delete(plan.folders[0].name)

        def recheck(self, session: Any, plan: Any) -> None:
            view = folders.load_view(session, plan.policy)
            name = plan.folders[0].name
            view.check(name, "delete", self.name)
            if folders.folder_status(session, name, ["MESSAGES"])["MESSAGES"]:
                raise api.WriteError("state_changed")

        def apply(self, run: Any, plan: Any) -> Any:
            name = plan.folders[0].name
            if folders.folder_status(run.session, name, ["MESSAGES"])["MESSAGES"]:
                return api.Outcome("not_done")
            for step in run.session.scope.steps:
                run.send(step)
            return api.Outcome("done")

    return {op.name: op for op in (Move(), Create(), Delete(), Rename())}
