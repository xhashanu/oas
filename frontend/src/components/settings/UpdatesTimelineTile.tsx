import { useMemo, useState } from "react";
import { Download, GitCommit, History, RefreshCw } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { List, ListItem } from "@astryxdesign/core/List";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Switch } from "@astryxdesign/core/Switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import {
  api,
  PullMainResult,
  SystemUpdateStatus,
  UpdateTimelineItem,
} from "../../api/client";
import { formatTime } from "../ui";

function badgeForTimelineItem(item: UpdateTimelineItem): {
  variant: "success" | "warning" | "error" | "info" | "neutral";
  label: string;
} {
  if (item.kind === "pending_commit") {
    return { variant: "warning", label: "Pending on origin/main" };
  }
  if (item.kind === "release_event") {
    if (item.status === "deployed") return { variant: "success", label: "Deployed" };
    if (item.status === "pulled") return { variant: "info", label: "Manual Pull" };
    if (item.status === "rolled_back") return { variant: "error", label: "Rolled Back" };
    return { variant: "neutral", label: item.status };
  }
  if (item.is_head) {
    return { variant: "success", label: "HEAD" };
  }
  return { variant: "neutral", label: "Commit" };
}

export function UpdatesTimelineTile({
  status,
  onStatusChange,
  onNotify,
}: {
  status: SystemUpdateStatus | null;
  onStatusChange: (next: SystemUpdateStatus) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [checking, setChecking] = useState(false);
  const [pulling, setPulling] = useState(false);
  const [runMigrations, setRunMigrations] = useState(false);
  const [filterKind, setFilterKind] = useState<"all" | "releases" | "pending" | "commits">("all");
  const [pullResult, setPullResult] = useState<PullMainResult | null>(null);

  const handleCheckRemote = async () => {
    setChecking(true);
    try {
      const next = await api.checkSystemUpdates();
      onStatusChange(next);
      onNotify(
        next.behind_count > 0
          ? `origin/main is ${next.behind_count} commit${next.behind_count === 1 ? "" : "s"} ahead`
          : "Up to date with origin/main"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to check origin/main", "error");
    } finally {
      setChecking(false);
    }
  };

  const handlePullMain = async () => {
    setPulling(true);
    try {
      const res = await api.pullMainBranch(runMigrations);
      setPullResult(res);
      onStatusChange(res.status);
      if (res.already_up_to_date) {
        onNotify("Already up to date with origin/main");
      } else {
        onNotify(
          `Pulled ${res.commits_pulled} update${res.commits_pulled === 1 ? "" : "s"} (${res.previous_sha.slice(0, 7)} to ${res.new_sha.slice(0, 7)})`
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to pull main branch", "error");
    } finally {
      setPulling(false);
    }
  };

  const filteredTimeline = useMemo(() => {
    const items = status?.timeline ?? [];
    if (filterKind === "all") return items;
    if (filterKind === "releases") return items.filter((i) => i.kind === "release_event");
    if (filterKind === "pending") return items.filter((i) => i.kind === "pending_commit");
    return items.filter((i) => i.kind === "commit");
  }, [status, filterKind]);

  if (!status) {
    return (
      <Card padding={5} elevation="low">
        <EmptyState title="Update status unavailable" isCompact />
      </Card>
    );
  }

  const release = status.current_release;
  const canPull =
    status.git_available &&
    !status.dirty &&
    (status.detached || status.branch === "main");

  return (
    <VStack gap={5}>
      {/* Active Version & Production Sync Card */}
      <Card padding={5} elevation="low">
        <VStack gap={4}>
          <HStack justify="between" align="center" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <HStack gap={2} align="center" wrap="wrap">
                <Heading level={3}>Active Version &amp; Main Branch Sync</Heading>
                <Badge variant="info" label={`v${status.app_version}`} />
                {status.git_available ? (
                  status.behind_count > 0 ? (
                    <Badge
                      variant="warning"
                      label={`${status.behind_count} behind origin/main`}
                    />
                  ) : (
                    <Badge variant="success" label="Up to date with origin/main" />
                  )
                ) : (
                  <Badge variant="neutral" label="Git Unavailable" />
                )}
                {release?.tag && !status.release_matches_head ? (
                  <Badge
                    variant="info"
                    label={`Ahead of last release deploy (${release.tag})`}
                  />
                ) : null}
              </HStack>
              <Text type="supporting" color="secondary">
                Inspect the running commit, Alembic schema revision, and last production release, or pull origin/main directly.
              </Text>
            </VStack>

            <HStack gap={2} align="center" wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                isLoading={checking}
                isDisabled={!status.git_available || pulling}
                icon={<Icon icon={RefreshCw} size="xsm" />}
                label="Check origin/main"
                onClick={() => void handleCheckRemote()}
              />
              <Button
                variant="primary"
                size="sm"
                isLoading={pulling}
                isDisabled={!canPull || checking}
                icon={<Icon icon={Download} size="xsm" />}
                label="Pull main Branch"
                onClick={() => void handlePullMain()}
              />
            </HStack>
          </HStack>

          <Divider />

          <MetadataList columns="multi" orientation="horizontal">
            <MetadataListItem label="Current Version">
              {status.head_short_sha ?? "N/A"} {status.head_message ? `· ${status.head_message}` : ""}
            </MetadataListItem>
            <MetadataListItem label="Branch">
              {status.detached ? "detached" : status.branch ?? "unknown"} (
              {status.dirty ? `${status.dirty_files.length} local edits` : "Clean"})
            </MetadataListItem>
            <MetadataListItem label="Last Production Release">
              {release?.tag ?? "Local"} ·{" "}
              {release?.deployed_at_utc ? formatTime(release.deployed_at_utc) : "Not deployed via script"}
            </MetadataListItem>
            <MetadataListItem label="Database Schema">
              {status.alembic_revision ?? "uninitialized"}
            </MetadataListItem>
          </MetadataList>

          <HStack justify="between" align="center" wrap="wrap" gap={3}>
            <Switch
              label="Run alembic upgrade head after pulling main (optional)"
              value={runMigrations}
              onChange={setRunMigrations}
            />
            {status.dirty ? (
              <Text type="supporting" color="secondary">
                Pull disabled: commit or stash tracked changes ({status.dirty_files.slice(0, 3).join(", ")})
              </Text>
            ) : !status.detached && status.branch && status.branch !== "main" ? (
              <Text type="supporting" color="secondary">
                Pull disabled: currently on branch &apos;{status.branch}&apos; (switch to main first)
              </Text>
            ) : null}
          </HStack>

          {pullResult && (
            <VStack gap={2}>
              <Banner
                status={pullResult.already_up_to_date ? "info" : "success"}
                container="section"
                title={
                  pullResult.already_up_to_date
                    ? "Already up to date with origin/main"
                    : `Pulled ${pullResult.commits_pulled} update(s) (${pullResult.previous_sha.slice(0, 7)} to ${pullResult.new_sha.slice(0, 7)})`
                }
                description={[
                  pullResult.frontend_changed ? "Frontend files changed (rebuild/release needed)." : null,
                  pullResult.migrations_changed
                    ? pullResult.migrations_ran
                      ? `Migrations applied: ${pullResult.migrations_output ?? "ok"}.`
                      : "Alembic migrations changed (run oas db upgrade)."
                    : null,
                  pullResult.deps_changed ? "Dependencies changed (sync requirements.lock)." : null,
                  pullResult.restart_recommended ? "Service restart recommended to load updated Python code." : null,
                ]
                  .filter(Boolean)
                  .join(" ") || "Working tree updated cleanly."}
              />
              {pullResult.vps_finish_command ? (
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    VPS finish command (run over SSH if on production):
                  </Text>
                  <CodeBlock code={pullResult.vps_finish_command} language="bash" />
                </VStack>
              ) : null}
            </VStack>
          )}
        </VStack>
      </Card>

      {/* Chronological Updates & Deployment Timeline */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <VStack gap={0.5}>
              <HStack gap={2} align="center">
                <Icon icon={History} size="sm" />
                <Heading level={3}>Updates &amp; Deployment Timeline</Heading>
              </HStack>
              <Text type="supporting" color="secondary">
                Chronological feed of pending origin/main commits, production releases, manual pulls, and applied commits
              </Text>
            </VStack>
            <Selector
              label="Timeline Filter"
              isLabelHidden
              size="sm"
              options={[
                { value: "all", label: "All Events" },
                { value: "releases", label: "Deployments & Pulls" },
                { value: "pending", label: "Pending on origin/main" },
                { value: "commits", label: "Applied Commits" },
              ]}
              value={filterKind}
              onChange={(v) =>
                setFilterKind((v as "all" | "releases" | "pending" | "commits") || "all")
              }
            />
          </HStack>
          <Divider />
          <ScrollableArea axis="both" height={400} label="Updates timeline">
            {filteredTimeline.length === 0 ? (
              <EmptyState title="No timeline events match this filter" isCompact />
            ) : (
              <List hasDividers density="balanced" edge="flush">
                {filteredTimeline.map((item) => {
                  const badge = badgeForTimelineItem(item);
                  return (
                    <ListItem
                      key={item.id}
                      align="first-line"
                      startContent={<Icon icon={GitCommit} size="xsm" color="secondary" />}
                      label={item.title}
                      description={
                        <HStack gap={2} align="center" wrap="wrap">
                          <Badge variant={badge.variant} label={badge.label} />
                          {item.short_sha ? <Text type="code">{item.short_sha}</Text> : null}
                          {item.tag ? <Badge variant="neutral" label={item.tag} /> : null}
                        </HStack>
                      }
                      endContent={
                        <VStack gap={0.5} align="end">
                          <Text type="supporting" color="secondary">
                            {item.author}
                          </Text>
                          <Text type="supporting" color="secondary" hasTabularNumbers>
                            {item.timestamp ? formatTime(item.timestamp) : "—"}
                          </Text>
                        </VStack>
                      }
                    />
                  );
                })}
              </List>
            )}
          </ScrollableArea>
        </VStack>
      </Card>

      {/* Release & Pull History Table */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <Heading level={3}>Release &amp; Pull History</Heading>
          <Divider />
          <ScrollableArea axis="both" height={260} label="Release history table">
            <Table density="compact" dividers="rows" hasHover>
              <TableHeader>
                <TableRow isHeaderRow>
                  <TableHeaderCell>Event</TableHeaderCell>
                  <TableHeaderCell>Tag / Branch</TableHeaderCell>
                  <TableHeaderCell>Commit</TableHeaderCell>
                  <TableHeaderCell>Previous</TableHeaderCell>
                  <TableHeaderCell>Timestamp</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {status.release_history.map((entry, idx) => (
                  <TableRow key={`${entry.timestamp_utc}-${entry.commit_sha ?? idx}`}>
                    <TableCell>
                      <Badge
                        variant={
                          entry.event === "deployed"
                            ? "success"
                            : entry.event === "pulled"
                            ? "info"
                            : "error"
                        }
                        label={entry.event}
                      />
                    </TableCell>
                    <TableCell>
                      <Text type="code">{entry.tag || entry.branch || "—"}</Text>
                    </TableCell>
                    <TableCell>
                      <Text type="code">
                        {entry.commit_sha ? entry.commit_sha.slice(0, 7) : "—"}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Text type="code" color="secondary">
                        {entry.prev_tag || (entry.prev_sha ? entry.prev_sha.slice(0, 7) : "—")}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Text type="supporting" color="secondary" hasTabularNumbers>
                        {entry.timestamp_utc ? formatTime(entry.timestamp_utc) : "—"}
                      </Text>
                    </TableCell>
                  </TableRow>
                ))}
                {status.release_history.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={5}>
                      <EmptyState title="No release or pull events recorded yet" isCompact />
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </ScrollableArea>
        </VStack>
      </Card>
    </VStack>
  );
}
