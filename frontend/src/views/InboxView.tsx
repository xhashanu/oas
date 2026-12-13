import { useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { MailboxView } from "./MailboxView";
import { RepliesView } from "./RepliesView";

export type InboxSubtab = "mailbox" | "replies";

export function InboxView({
  initialSubtab = "mailbox",
  onClearInitialSubtab,
  initialThread,
  onClearInitialThread,
  initialComposeTo,
  onClearComposeTo,
  unhandledRepliesCount = 0,
  onNavigate,
  onNotify,
}: {
  initialSubtab?: InboxSubtab;
  onClearInitialSubtab?: () => void;
  initialThread?: { accountId?: number; threadId?: string } | null;
  onClearInitialThread?: () => void;
  initialComposeTo?: string | null;
  onClearComposeTo?: () => void;
  unhandledRepliesCount?: number;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [subtab, setSubtab] = useState<InboxSubtab>(initialSubtab);
  const [mailboxTarget, setMailboxTarget] = useState<{ accountId?: number; threadId?: string } | null>(
    initialThread ?? null
  );

  useEffect(() => {
    if (initialSubtab) {
      setSubtab(initialSubtab);
      onClearInitialSubtab?.();
    }
  }, [initialSubtab, onClearInitialSubtab]);

  useEffect(() => {
    if (initialThread) {
      setMailboxTarget(initialThread);
      setSubtab("mailbox");
      onClearInitialThread?.();
    }
  }, [initialThread, onClearInitialThread]);

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Inbox &amp; Replies</Heading>
              <Text type="supporting" color="secondary">
                Read incoming emails, reply directly, and send follow-up messages from your connected accounts
              </Text>
            </VStack>
            <Link onClick={() => onNavigate("settings?tile=workspaces")}>
              Manage Email Accounts
            </Link>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            <TabList
              value={subtab}
              onChange={(val) => setSubtab(val as InboxSubtab)}
              hasDivider
            >
              <Tab value="mailbox" label="Gmail Mailbox & Compose" />
              <Tab
                value="replies"
                label="Replies Triage"
                endContent={
                  unhandledRepliesCount > 0 ? (
                    <Badge variant="info" label={String(unhandledRepliesCount)} />
                  ) : undefined
                }
              />
            </TabList>

            {subtab === "mailbox" ? (
              <MailboxView
                embedded
                onNotify={onNotify}
                onNavigate={onNavigate}
                initialThread={mailboxTarget}
                onClearInitialThread={() => setMailboxTarget(null)}
                initialComposeTo={initialComposeTo}
                onClearComposeTo={onClearComposeTo}
              />
            ) : (
              <RepliesView
                embedded
                onNotify={onNotify}
                onOpenMailboxThread={(accountId, threadId) => {
                  setMailboxTarget({ accountId, threadId });
                  setSubtab("mailbox");
                }}
              />
            )}
          </VStack>
        </LayoutContent>
      }
    />
  );
}
