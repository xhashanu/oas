import { Zap } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/Stack";
import { Tooltip } from "@astryxdesign/core/Tooltip";
import { SyncStateItem } from "../api/client";
import { StatusIndicator } from "./ui";

function parseUtcDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const trimmed = iso.trim();
  if (!trimmed) return null;
  // Backend stores naive UTC timestamps; normalize to UTC if offset/Z is omitted
  const hasZone = /(?:Z|[+-]\d{2}:\d{2})$/i.test(trimmed);
  const d = new Date(hasZone ? trimmed : `${trimmed}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatDurationMs(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  if (totalSec < 60) return "just now";
  const mins = Math.floor(totalSec / 60);
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  return `${days}d`;
}

export function formatSyncFreshnessText(
  state: SyncStateItem | null | undefined,
  options: { dirtyHashMode?: boolean } = {}
): string {
  if (!state || state.last_status === "never") {
    const saved = state?.calls_saved_count ?? 0;
    return `Not synced yet • ${saved} API calls saved`;
  }

  const now = Date.now();
  const syncedAt = parseUtcDate(state.last_synced_at);
  const nextAt = parseUtcDate(state.next_eligible_at);
  const saved = state.calls_saved_count ?? 0;

  const syncedPart = syncedAt
    ? syncedAt.getTime() > now - 60_000
      ? "Synced just now"
      : `Synced ${formatDurationMs(now - syncedAt.getTime())} ago`
    : "Never succeeded";

  if (state.last_status === "failed") {
    const backoffPart =
      nextAt && nextAt.getTime() > now
        ? `Retry backoff in ${formatDurationMs(nextAt.getTime() - now)}`
        : "Retry eligible now";
    return `${syncedPart} • ${backoffPart} • ${saved} API calls saved`;
  }

  if (options.dirtyHashMode) {
    return `${syncedPart} • Dirty-hash guard • ${saved} API calls saved`;
  }

  const nextPart =
    nextAt && nextAt.getTime() > now
      ? `Next auto-sync in ${formatDurationMs(nextAt.getTime() - now)}`
      : "Auto-sync eligible now";

  return `${syncedPart} • ${nextPart} • ${saved} API calls saved`;
}

export function SyncFreshnessBar({
  state,
  dirtyHashMode = false,
  onForceSync,
  syncing = false,
  forceLabel = "Force Sync Now",
  disabled = false,
}: {
  state: SyncStateItem | null | undefined;
  dirtyHashMode?: boolean;
  onForceSync?: () => void;
  syncing?: boolean;
  forceLabel?: string;
  disabled?: boolean;
}) {
  const isFailed = state?.last_status === "failed";
  const isOk = state?.last_status === "ok";
  const summary = formatSyncFreshnessText(state, { dirtyHashMode });
  const tooltipText = state?.last_error ?? state?.resource_key ?? "DB-first freshness state";

  return (
    <HStack gap={2} align="center" wrap="wrap">
      <Tooltip content={tooltipText}>
        <HStack gap={2} align="center">
          <StatusIndicator
            variant={isFailed ? "warning" : isOk ? "success" : "neutral"}
            text={summary}
          />
          {dirtyHashMode && isOk && <Badge variant="neutral" label="Hash Guard" />}
        </HStack>
      </Tooltip>

      {onForceSync && (
        <Button
          variant="secondary"
          size="sm"
          isLoading={syncing}
          isDisabled={syncing || disabled}
          icon={<Zap className="w-3.5 h-3.5" />}
          label={syncing ? "Forcing..." : forceLabel}
          tooltip="Owner-only: bypass 24h cooldown / hash check and fetch real-time upstream data"
          onClick={onForceSync}
        />
      )}
    </HStack>
  );
}
