import { useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError } from "../../../apis/fetch-client";
import { Button } from "../../component/Button";
import { ConfirmDialog } from "../../component/ConfirmDialog";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import {
  getGetMcpServerQueryKey,
  getListMcpServersQueryKey,
  useCreateMcpServer,
  useTestMcpConnection,
  useUpdateMcpServer,
} from "../../generated-apis-types/mcp/mcp";
import type {
  McpServerDetailSchema,
  McpTestResultSchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import { useConnectionDraft, type ConnectionDraft } from "../hook/useConnectionDraft";
import { FormInput, PasteInput } from "./ConnectionInputs";
import { McpErrorNotice } from "./McpErrorNotice";
import { ToolBadges } from "./ToolBadges";

type Step = "input" | "testing" | "result";

const RESULT_PREVIEW_TOOLS = 5;

interface ServerDialogProps {
  /** The server being edited; omit to add a new one. */
  readonly server?: McpServerDetailSchema;
  /** Focus the secret field first (the "Replace key" entry point). */
  readonly focusSecret?: boolean;
  readonly onClose: () => void;
}

function failure(error: unknown): McpTestResultSchema {
  const apiError = error instanceof ApiError ? error : null;
  return {
    ok: false,
    error_code: apiError?.code ?? null,
    http_status: null,
    detail: apiError?.detail ?? null,
  };
}

/**
 * Add or edit one MCP server: Paste JSON or Form, then Test, then Save.
 *
 * Save is offered only after a passing test of the exact values on screen,
 * and the backend re-tests on save anyway. While a test or save runs the
 * dialog cannot be dismissed by Escape or the wash; Cancel stays available.
 */
export function ServerDialog({ server, focusSecret = false, onClose }: ServerDialogProps) {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const ids = useId();
  const draft = useConnectionDraft(server);

  const [step, setStep] = useState<Step>("input");
  const [result, setResult] = useState<McpTestResultSchema | null>(null);
  const [testedKey, setTestedKey] = useState<string | null>(null);
  const run = useRef(0);

  const testMutation = useTestMcpConnection();
  const createMutation = useCreateMcpServer();
  const updateMutation = useUpdateMcpServer();
  const saving = createMutation.isPending || updateMutation.isPending;

  const runTest = async () => {
    run.current += 1;
    const ticket = run.current;
    setStep("testing");
    let outcome: McpTestResultSchema;
    try {
      outcome = await testMutation.mutateAsync({
        data: { ...draft.payload, server_id: server?.id ?? null },
      });
    } catch (error) {
      outcome = failure(error);
    }
    // A cancelled test is ignored when its answer arrives.
    if (ticket !== run.current) return;
    setResult(outcome);
    setTestedKey(outcome.ok ? draft.payloadKey : null);
    setStep("result");
  };

  const cancelTest = () => {
    run.current += 1;
    setStep("input");
  };

  const save = async () => {
    if (testedKey !== draft.payloadKey) {
      setStep("input");
      toast.info(t("mcp.dialog.changedAfterTest"));
      return;
    }
    try {
      const saved = server
        ? await updateMutation.mutateAsync({ serverId: server.id, data: draft.payload })
        : await createMutation.mutateAsync({ data: draft.payload });
      queryClient.setQueryData(getGetMcpServerQueryKey(saved.id), saved);
      await queryClient.invalidateQueries({ queryKey: getListMcpServersQueryKey() });
      toast.success(
        t(server ? "mcp.dialog.updated" : "mcp.dialog.saved", { name: saved.display_name }),
      );
      onClose();
      if (!server) navigate(`/mcp/${saved.id}`);
    } catch (error) {
      setTestedKey(null);
      setResult(failure(error));
    }
  };

  const dismiss = () => {
    if (step === "testing" || saving) return;
    onClose();
  };

  return (
    <ConfirmDialog
      size="md"
      eyebrow={server ? t("mcp.dialog.editEyebrow") : t("mcp.dialog.addEyebrow")}
      title={
        server ? t("mcp.dialog.editTitle", { name: server.display_name }) : t("mcp.dialog.addTitle")
      }
      onClose={dismiss}
      actions={
        <DialogActions
          step={step}
          ok={result?.ok === true}
          canTest={draft.canTest}
          saving={saving}
          onCancel={onClose}
          onCancelTest={cancelTest}
          onTest={() => void runTest()}
          onBack={() => setStep("input")}
          onSave={() => void save()}
        />
      }
    >
      <div className="mcp-dialog">
        {step === "input" ? (
          <DraftInput
            ids={ids}
            draft={draft}
            focusSecret={focusSecret}
            keepCustom={server?.auth_kind === "custom"}
          />
        ) : null}
        {step === "testing" ? (
          <div className="mcp-testing" role="status" aria-live="polite">
            <span className="mcp-spinner" aria-hidden="true" />
            <div>
              <p className="mcp-testing__title">{t("mcp.dialog.testing", { name: draft.label })}</p>
              <p className="field-help">{t("mcp.dialog.testingSteps")}</p>
            </div>
          </div>
        ) : null}
        {step === "result" && result !== null ? (
          <TestOutcome result={result} />
        ) : null}
      </div>
    </ConfirmDialog>
  );
}

function DraftInput({
  ids,
  draft,
  focusSecret,
  keepCustom,
}: {
  readonly ids: string;
  readonly draft: ConnectionDraft;
  readonly focusSecret: boolean;
  readonly keepCustom: boolean;
}) {
  const { t } = useI18n();
  return (
    <>
      {draft.editing ? null : (
        <div className="mcp-tabs" role="radiogroup" aria-label={t("mcp.dialog.modeLabel")}>
          {(["paste", "form"] as const).map((item) => (
            <button
              key={item}
              type="button"
              role="radio"
              aria-checked={draft.mode === item}
              className={`mcp-tabs__tab${draft.mode === item ? " is-active" : ""}`}
              onClick={() => draft.setMode(item)}
            >
              {item === "paste" ? t("mcp.dialog.paste") : t("mcp.dialog.form")}
            </button>
          ))}
        </div>
      )}
      {draft.mode === "paste" ? (
        <PasteInput ids={ids} draft={draft} />
      ) : (
        <FormInput ids={ids} draft={draft} focusSecret={focusSecret} keepCustom={keepCustom} />
      )}
    </>
  );
}

function DialogActions({
  step,
  ok,
  canTest,
  saving,
  onCancel,
  onCancelTest,
  onTest,
  onBack,
  onSave,
}: {
  readonly step: Step;
  readonly ok: boolean;
  readonly canTest: boolean;
  readonly saving: boolean;
  readonly onCancel: () => void;
  readonly onCancelTest: () => void;
  readonly onTest: () => void;
  readonly onBack: () => void;
  readonly onSave: () => void;
}) {
  const { t } = useI18n();
  let buttons;
  if (step === "input") {
    buttons = (
      <>
        <Button variant="ghost" size="sm" onClick={onCancel}>
          {t("mcp.dialog.cancel")}
        </Button>
        <Button variant="primary" size="sm" disabled={!canTest} onClick={onTest}>
          {t("mcp.dialog.test")}
          <Icon name="arrow-right" size={14} />
        </Button>
      </>
    );
  } else if (step === "testing") {
    buttons = (
      <Button variant="ghost" size="sm" onClick={onCancelTest}>
        {t("mcp.dialog.cancel")}
      </Button>
    );
  } else if (ok) {
    buttons = (
      <>
        <Button variant="ghost" size="sm" disabled={saving} onClick={onBack}>
          {t("mcp.dialog.back")}
        </Button>
        <Button variant="primary" size="sm" disabled={saving} onClick={onSave}>
          {saving ? t("mcp.dialog.saving") : t("mcp.dialog.save")}
        </Button>
      </>
    );
  } else {
    buttons = (
      <>
        <Button variant="ghost" size="sm" onClick={onBack}>
          {t("mcp.dialog.back")}
        </Button>
        <Button variant="primary" size="sm" disabled={!canTest} onClick={onTest}>
          {t("mcp.dialog.testAgain")}
        </Button>
      </>
    );
  }
  return <div className="mcp-dialog__actions">{buttons}</div>;
}

function TestOutcome({ result }: { readonly result: McpTestResultSchema }) {
  const { t, formatNumber } = useI18n();
  const [showAll, setShowAll] = useState(false);
  if (!result.ok) {
    return (
      <McpErrorNotice
        code={result.error_code}
        httpStatus={result.http_status}
        detail={result.detail}
        focusOnMount
      />
    );
  }
  const tools = result.tools ?? [];
  const visible = showAll ? tools : tools.slice(0, RESULT_PREVIEW_TOOLS);
  const count = result.tool_count ?? tools.length;
  return (
    <div className="mcp-result" role="status">
      <h3 className="mcp-result__title" tabIndex={-1}>
        <span className="mcp-dot mcp-dot--ok" aria-hidden="true" />
        {count === 1
          ? t("mcp.dialog.connectedOne")
          : t("mcp.dialog.connected", { count: formatNumber(count) })}
      </h3>
      {result.display_url ? <p className="mcp-result__url">{result.display_url}</p> : null}
      <ul className="mcp-result__tools">
        {visible.map((tool) => (
          <li key={tool.name}>
            <code>{tool.name}</code>
            <ToolBadges readOnly={tool.read_only} destructive={tool.destructive} />
          </li>
        ))}
      </ul>
      {tools.length > RESULT_PREVIEW_TOOLS && !showAll ? (
        <Button variant="ghost" size="sm" onClick={() => setShowAll(true)}>
          {t("mcp.dialog.showAll", { count: formatNumber(tools.length) })}
        </Button>
      ) : null}
      {result.skipped_tools ? (
        <p className="field-help">
          {t("mcp.dialog.skipped", { count: formatNumber(result.skipped_tools) })}
        </p>
      ) : null}
      {result.truncated_tools ? <p className="field-help">{t("mcp.dialog.truncated")}</p> : null}
    </div>
  );
}
