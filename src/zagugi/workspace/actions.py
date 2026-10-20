"""Host-only approved file mutations. Approval IDs never become model permissions."""

from uuid import UUID

from zagugi.security.approvals import ApprovalError, ApprovalStore
from zagugi.tools.filesystem import DeleteArgs, EditArgs, WriteArgs
from zagugi.workspace.manager import Workspace, digest, unified_diff
from zagugi.workspace.paths import WorkspaceError


class WorkspaceActions:
    def __init__(self, workspace: Workspace, approvals: ApprovalStore):
        self.workspace = workspace
        self.approvals = approvals

    def _preview(self, state, action, arguments):
        schemas = {"delete_file": DeleteArgs, "write_file": WriteArgs, "edit_file": EditArgs}
        if action not in schemas:
            raise ApprovalError("unsupported_action")
        args = schemas[action].model_validate(arguments)
        path, before = self.workspace._checked(state, args.path)
        if action == "write_file":
            if before is not None:
                raise WorkspaceError("file_exists_use_edit")
            after = args.content.encode()
        else:
            if before is None or digest(before) != args.expected_hash:
                raise WorkspaceError("version_conflict")
            if action == "delete_file":
                after = None
            else:
                text = before.decode("utf-8")
                if text.count(args.old_text) != 1:
                    raise WorkspaceError("match_not_unique")
                after = text.replace(args.old_text, args.new_text, 1).encode()
        if after == before:
            raise WorkspaceError("no_change")
        if after is not None and len(after) > self.workspace.settings.max_file_bytes:
            raise WorkspaceError("file_too_large")
        diff = unified_diff(
            before or b"", after or b"", path.relative_to(self.workspace.root).as_posix()
        )
        return path, before, after, diff

    def prepare(self, task_id: UUID, action: str, arguments: dict) -> dict:
        with self.workspace.lock:
            state = self.workspace._load()
            _, _, _, diff = self._preview(state, action, arguments)
            approval = self.approvals.request(
                task_id=task_id,
                workspace=str(self.workspace.root.resolve()),
                revision=state["revision"],
                action=action,
                payload={"arguments": arguments, "diff_hash": digest(diff.encode())},
                ttl_seconds=self.workspace.settings.approval_ttl_seconds,
            )
            return {"approval": approval, "diff": diff}

    def execute(self, task_id: UUID, approval_id: str) -> dict:
        with self.workspace.lock:
            state = self.workspace._load()
            record = self.approvals.get(approval_id)
            binding = record["binding"]
            path, before, after, diff = self._preview(
                state, binding["action"], binding["payload"]["arguments"]
            )
            expected = {
                **binding,
                "task_id": str(task_id),
                "revision": state["revision"],
                "workspace": str(self.workspace.root.resolve()),
                "payload": {**binding["payload"], "diff_hash": digest(diff.encode())},
            }
            self.approvals.consume(approval_id, expected)
            return self.workspace._commit(
                state, path, before, after, binding["action"], approved=True
            )
