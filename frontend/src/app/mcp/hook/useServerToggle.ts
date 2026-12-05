import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { useToast } from "../../component/Toast";
import {
  getGetMcpServerQueryKey,
  getListMcpServersQueryKey,
  usePatchMcpServer,
} from "../../generated-apis-types/mcp/mcp";
import { useI18n } from "../../i18n";
import { mcpErrorMessage } from "../component/McpErrorNotice";

interface ToggleTarget {
  readonly id: number;
  readonly display_name: string;
}

/** Turn one server on or off, with an Undo on the toast. */
export function useServerToggle() {
  const { t } = useI18n();
  const toast = useToast();
  const queryClient = useQueryClient();
  const patch = usePatchMcpServer();

  const run = useCallback(
    async (server: ToggleTarget, enabled: boolean): Promise<boolean> => {
      try {
        const updated = await patch.mutateAsync({ serverId: server.id, data: { enabled } });
        queryClient.setQueryData(getGetMcpServerQueryKey(server.id), updated);
        await queryClient.invalidateQueries({ queryKey: getListMcpServersQueryKey() });
        return true;
      } catch (error) {
        toast.error(mcpErrorMessage(error, t));
        return false;
      }
    },
    [patch, queryClient, t, toast],
  );

  const toggle = useCallback(
    async (server: ToggleTarget, enabled: boolean) => {
      if (!(await run(server, enabled))) return;
      const message = enabled
        ? t("mcp.row.enabledToast", { name: server.display_name })
        : t("mcp.row.disabledToast", { name: server.display_name });
      toast.info(message, {
        action: { label: t("mcp.row.undo"), onAction: () => void run(server, !enabled) },
      });
    },
    [run, t, toast],
  );

  return { toggle, pending: patch.isPending };
}
