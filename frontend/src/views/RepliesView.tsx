import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { AlertDialog } from "@astryxdesign/core/AlertDialog";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { api, ReplyAction, ReplyItem } from "../api/client";
import { formatTime, StatusBadge, StatusIndicator } from "../components/ui";

const CLASSIFICATION_OPTIONS = [
  "all",
  "unclassified",
  "positive",
  "question",
  "feature_request",
  "opt_out",
  "hard_bounce",
  "soft_bounce",
  "ooo",
].map((c) => ({ value: c, label: c === "all" ? "All Classifications" : c }));

const STATUS_OPTIONS = ["all", "new", "triaged", "handled", "ignored"].map((s) => ({
  value: s,
  label: s === "all" ? "All Statuses" : s,
}));

export function RepliesView({
  onNotify,
  onOpenMailboxThread,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onOpenMailboxThread?: (accountId: number, threadId: string) => void;
  embedded?: boolean;
}) {
  const [replies, setReplies] = useState<ReplyItem[]>([]);
  const [classification, setClassification] = useState("all");
  const [status, setStatus] = useState("all");
  const [suppressConfirmId, setSuppressConfirmId] = useState<number | null>(null);
  const [suppressing, setSuppressing] = useState(false);

  const load = async () => {
    try {
      const res = await api.listReplies(classification, status);
      setReplies(res.replies);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load replies", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [classification, status]);

  const act = async (replyId: number, action: ReplyAction) => {
    try {
      await api.handleReply(replyId, action);
      onNotify(`Reply #${replyId} marked '${action}'`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Action failed", "error");
    }
  };

  const confirmSuppress = async () => {
    if (suppressConfirmId === null) return;
    setSuppressing(true);
    try {
      await api.handleReply(suppressConfirmId, "suppress");
      onNotify(`Reply #${suppressConfirmId} suppressed & contact added to blocklist`);
      setSuppressConfirmId(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Suppression failed", "error");
    } finally {
      setSuppressing(false);
    }
  };

  const repliesToolbar = (
    <HStack gap={2} align="center" wrap="wrap">
      <Selector
        label="Filter classification"
        isLabelHidden
        size="sm"
        width={185}
        options={CLASSIFICATION_OPTIONS}
        value={classification}
        onChange={(val) => setClassification(val)}
      />
      <Selector
        label="Filter status"
        isLabelHidden
        size="sm"
        width={150}
        options={STATUS_OPTIONS}
        value={status}
        onChange={(val) => setStatus(val)}
      />
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh replies"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        onClick={() => void load()}
      />
    </HStack>
  );

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        embedded ? undefined : (
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Replies &amp; Triage</Heading>
                <Text type="supporting" color="secondary">
                  Classify inbound replies, record link wins, invoke Updater PRs, or suppress opt-outs
                </Text>
              </VStack>
              {repliesToolbar}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={3}>
            {embedded && <HStack justify="end">{repliesToolbar}</HStack>}
            {replies.map((r) => (
              <Card key={r.id} padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="start" gap={3} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>
                        Reply #{r.id} from {r.from_email}
                      </Heading>
                      <Text type="supporting" color="secondary">
                        Domain: {r.prospect_domain ?? "unmatched"} · Received {formatTime(r.received_at)}
                      </Text>
                    </VStack>
                    <HStack gap={2} align="center">
                      <StatusBadge value={r.classification} />
                      <StatusBadge value={r.status} />
                    </HStack>
                  </HStack>

                  {r.original_subject && (
                    <Text type="supporting" color="secondary">
                      Thread original: <Text type="label">{r.original_subject}</Text>
                    </Text>
                  )}

                  <Text type="label">{r.subject ?? "(no subject)"}</Text>

                  <Section variant="muted" padding={3}>
                    <pre className="text-xs font-sans whitespace-pre-wrap m-0">
                      {r.body_text}
                    </pre>
                  </Section>

                  <Divider />

                  {r.status !== "handled" ? (
                    <HStack gap={2} wrap="wrap">
                      <Button
                        variant="primary"
                        size="sm"
                        label="Log Win"
                        onClick={() => void act(r.id, "log_win")}
                      />
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Invoke Updater"
                        onClick={() => void act(r.id, "invoke_updater")}
                      />
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Human Reply"
                        onClick={() => void act(r.id, "draft_human_reply")}
                      />
                      <Button
                        variant="ghost"
                        size="sm"
                        label="Ignore"
                        onClick={() => void act(r.id, "ignore")}
                      />
                      {r.workspace_account_id && r.gmail_thread_id && onOpenMailboxThread && (
                        <Button
                          variant="secondary"
                          size="sm"
                          label="View Thread in Mailbox"
                          onClick={() =>
                            onOpenMailboxThread(
                              Number(r.workspace_account_id),
                              String(r.gmail_thread_id)
                            )
                          }
                        />
                      )}
                      <Button
                        variant="destructive"
                        size="sm"
                        label="Suppress"
                        onClick={() => setSuppressConfirmId(r.id)}
                      />
                    </HStack>
                  ) : (
                    <HStack justify="between" align="center" wrap="wrap" gap={2}>
                      <StatusIndicator
                        variant="success"
                        text={`Handled (${r.action_taken ?? "done"}) by ${r.handled_by} at ${formatTime(r.handled_at)}`}
                      />
                      {r.workspace_account_id && r.gmail_thread_id && onOpenMailboxThread && (
                        <Button
                          variant="secondary"
                          size="sm"
                          label="View Thread in Mailbox"
                          onClick={() =>
                            onOpenMailboxThread(
                              Number(r.workspace_account_id),
                              String(r.gmail_thread_id)
                            )
                          }
                        />
                      )}
                    </HStack>
                  )}
                </VStack>
              </Card>
            ))}

            {replies.length === 0 && (
              <Card padding={6} elevation="low">
                <EmptyState
                  title="No replies found"
                  description="Try clearing the classification or status filters above."
                  isCompact
                />
              </Card>
            )}
          </VStack>

          <AlertDialog
            isOpen={suppressConfirmId !== null}
            onOpenChange={(open) => {
              if (!open) setSuppressConfirmId(null);
            }}
            title="Suppress Contact & Domain?"
            description="This marks the reply suppressed and adds the sender to the global outbound blocklist."
            actionLabel="Suppress Contact"
            cancelLabel="Cancel"
            actionVariant="destructive"
            isActionLoading={suppressing}
            onAction={() => void confirmSuppress()}
          />
        </LayoutContent>
      }
    />
  );
}
