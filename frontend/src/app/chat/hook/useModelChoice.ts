import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";

import { useToast } from "../../component/Toast";
import {
  getGetAgentConversationQueryKey,
  getGetAgentScheduleQueryKey,
  getListAgentSchedulesQueryKey,
  useUpdateAgentConversation,
} from "../../generated-apis-types/agent/agent";
import { useGetMyModelAssignment } from "../../generated-apis-types/model-assignments/model-assignments";
import type {
  AgentConversationDetailSchema,
  AgentConversationSchema,
  AgentScheduleSchema,
} from "../../generated-apis-types/schemas";
import { useI18n } from "../../i18n";
import {
  choiceOptions,
  conversationDefault,
  endpointInUse,
  pickerVisible,
  resolveChoice,
  type ModelChoiceOption,
  type ModelDefault,
} from "../model-choice";

interface Override {
  readonly conversationId: number;
  readonly value: number | null;
}

export interface ModelChoiceState {
  /** Whether the composer shows the picker at all. */
  readonly visible: boolean;
  readonly options: readonly ModelChoiceOption[];
  readonly value: number | null;
  readonly fallback: ModelDefault;
  readonly unavailableLabel: string | null;
  readonly status: "loading" | "error" | "ready";
  readonly saving: boolean;
  /** The endpoint that answers next, for the header tooltip; null before the assignment loads. */
  readonly inUse: { readonly label: string | null; readonly model: string | null } | null;
  /** The pending choice of a new conversation, sent on create. */
  readonly pendingEndpointId: number | null;
  readonly change: (endpointId: number | null) => void;
  readonly resetPending: () => void;
}

/**
 * The conversation's model choice: the account's selectable endpoints, what
 * Default resolves to (the schedule slot for a schedule's conversation), and
 * an optimistic save. A new conversation keeps its choice in page state until
 * it is created.
 */
export function useModelChoice(
  conversationId: number | null,
  conversation: AgentConversationDetailSchema | null,
  schedule: AgentScheduleSchema | null,
): ModelChoiceState {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const assignmentQuery = useGetMyModelAssignment({ query: { staleTime: 60_000 } });
  const updateConversation = useUpdateAgentConversation();
  const [pendingEndpointId, setPendingEndpointId] = useState<number | null>(null);
  const [override, setOverride] = useState<Override | null>(null);

  const assignment = assignmentQuery.data;
  const options = useMemo(() => choiceOptions(assignment), [assignment]);
  const fallback = useMemo(
    () => conversationDefault(assignment, schedule !== null),
    [assignment, schedule],
  );

  let value: number | null;
  if (conversationId === null) {
    value = pendingEndpointId;
  } else if (override?.conversationId === conversationId) {
    value = override.value;
  } else {
    value = conversation?.chat_endpoint_id ?? null;
  }

  let status: ModelChoiceState["status"] = "ready";
  if (assignmentQuery.isLoading) {
    status = "loading";
  } else if (assignmentQuery.isError || !assignment) {
    status = "error";
  }

  const resolved = resolveChoice(options, value, fallback);
  const saving = override !== null && override.conversationId === conversationId;

  const change = useCallback(
    (endpointId: number | null) => {
      if (conversationId === null) {
        setPendingEndpointId(endpointId);
        return;
      }
      setOverride({ conversationId, value: endpointId });
      updateConversation.mutate(
        { conversationId, data: { chat_endpoint_id: endpointId } },
        {
          onSuccess: (updated: AgentConversationSchema) => {
            // The detail carries entries the patch response does not; merge
            // the conversation fields into every cached page of it.
            queryClient.setQueriesData<AgentConversationDetailSchema>(
              { queryKey: getGetAgentConversationQueryKey(conversationId) },
              (current) => (current ? { ...current, ...updated } : current),
            );
            if (schedule) {
              // A schedule's conversation and the schedule share one choice.
              void queryClient.invalidateQueries({
                queryKey: getListAgentSchedulesQueryKey(),
              });
              void queryClient.invalidateQueries({
                queryKey: getGetAgentScheduleQueryKey(schedule.id),
              });
            }
          },
          onError: () => {
            toast.error(t("chat.model.saveError"));
          },
          onSettled: () => {
            setOverride((current) =>
              current?.conversationId === conversationId ? null : current,
            );
          },
        },
      );
    },
    [conversationId, queryClient, schedule, t, toast, updateConversation],
  );

  const resetPending = useCallback(() => setPendingEndpointId(null), []);

  return {
    visible: status !== "ready" ? value !== null : pickerVisible(options, value, fallback.id),
    options,
    value,
    fallback,
    // The conversation records the provider and model it last ran on.
    unavailableLabel: conversation?.model ?? null,
    status,
    saving,
    inUse: status === "ready" && resolved.kind !== "unavailable" ? endpointInUse(resolved) : null,
    pendingEndpointId,
    change,
    resetPending,
  };
}
