import { useCallback, useEffect, useMemo, useState } from "react";
import { CheckCircle2, Monitor, RefreshCw, Search } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import {
  Layout,
  LayoutContent,
  LayoutHeader,
  LayoutPanel,
} from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { Section } from "@astryxdesign/core/Section";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import {
  api,
  BacklinkActionItem,
  BacklinkStatsResponse,
  BrandKit,
  PortalCredentialItem,
} from "../api/client";
import { HumanActionGuide } from "../components/HumanActionGuide";
import { Sheet } from "../components/Sheet";
import { formatTime, LoadingState, StatusBadge } from "../components/ui";
import { buildHumanActionGuide } from "../utils/humanActionPlaybook";
import { formatFunnelLabel, formatStatusLabel } from "../utils/plainLabels";

type QueueScope = "needs_human" | "pending_approval" | "failed";

export function HumanTasksView({
  onNotify,
  onNavigate,
  onOpenLiveBrowser,
  onRefreshOverview,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onOpenLiveBrowser: (
    url: string,
    actionId?: number,
    opts?: { mode?: "load_human_queue"; includeFailed?: boolean }
  ) => void;
  onRefreshOverview?: () => void;
}) {
  const isCompactViewport = useMediaQuery("(max-width: 1024px)");
  const [scope, setScope] = useState<QueueScope>("needs_human");
  const [search, setSearch] = useState("");
  const [actions, setActions] = useState<BacklinkActionItem[]>([]);
  const [stats, setStats] = useState<BacklinkStatsResponse | null>(null);
  const [brandKit, setBrandKit] = useState<BrandKit | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<BacklinkActionItem | null>(null);
  const [domainCreds, setDomainCreds] = useState<PortalCredentialItem[]>([]);
  const [mobileSheetOpen, setMobileSheetOpen] = useState(false);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    try {
      const apiStatus =
        scope === "needs_human"
          ? "needs_human_action"
          : scope === "pending_approval"
          ? "pending_approval"
          : "failed";
      const [statsRes, listRes, kitRes] = await Promise.all([
        api.getBacklinksStats(),
        api.listBacklinkActions({ status: apiStatus, limit: 150 }),
        api.getBrandKit().catch(() => null),
      ]);
      setStats(statsRes);
      setActions(listRes.actions);
      if (kitRes) setBrandKit(kitRes);

      setSelectedId((prev) => {
        if (prev && listRes.actions.some((a) => a.id === prev)) return prev;
        return listRes.actions[0]?.id ?? null;
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load human tasks", "error");
    } finally {
      setLoading(false);
    }
  }, [scope, onNotify]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  useEffect(() => {
    if (!selectedId) {
      setSelectedDetail(null);
      setDomainCreds([]);
      return;
    }
    const localMatch = actions.find((a) => a.id === selectedId) ?? null;
    if (localMatch) setSelectedDetail(localMatch);
    let cancelled = false;
    api
      .getBacklinkAction(selectedId)
      .then((fresh) => {
        if (cancelled) return;
        setSelectedDetail(fresh);
        return api.listCredentials({ search: fresh.target_domain, limit: 10 });
      })
      .then((credRes) => {
        if (!cancelled && credRes) {
          setDomainCreds(credRes.credentials ?? []);
        }
      })
      .catch(() => {
        // Keep fallback summary row if detail fetch fails
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, actions]);

  const filteredActions = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return actions;
    return actions.filter(
      (a) =>
        a.target_domain.toLowerCase().includes(q) ||
        a.target_url.toLowerCase().includes(q) ||
        (a.needs_human_reason ?? "").toLowerCase().includes(q) ||
        formatFunnelLabel(a.funnel).toLowerCase().includes(q)
    );
  }, [actions, search]);

  const activeItem =
    selectedDetail && selectedDetail.id === selectedId
      ? selectedDetail
      : filteredActions.find((a) => a.id === selectedId) ?? filteredActions[0] ?? null;

  const browserEnabled = Boolean(stats?.browser_quota?.owner_live_browser_enabled ?? true);
  const needsHumanTotal = stats?.totals.needs_human_action ?? 0;
  const pendingApprovalTotal = stats?.totals.pending_approval ?? 0;
  const failedTotal = stats?.totals.failed ?? 0;

  const handleResume = async (action: BacklinkActionItem) => {
    setBusy(true);
    try {
      const res = await api.resumeBacklinkAction(action.id, false);
      onNotify(
        res.action?.status === "needs_human_action"
          ? `${action.target_domain} still needs a check before continuing`
          : `Assistant resumed ${action.target_domain}`
      );
      await loadQueue();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not resume task", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleStartInteractiveChrome = async (action: BacklinkActionItem) => {
    setBusy(true);
    try {
      const res = await api.startBacklinkHandoffBrowser(action.id);
      onNotify(
        res.already_active
          ? `Local browser window is already open for ${action.target_domain}`
          : `Opened local browser for ${action.target_domain}`
      );
      const fresh = await api.getBacklinkAction(action.id).catch(() => null);
      if (fresh) setSelectedDetail(fresh);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not open local browser", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleCompleteInteractiveChrome = async (action: BacklinkActionItem) => {
    setBusy(true);
    try {
      await api.completeBacklinkHandoffBrowser(action.id, true);
      onNotify(`Saved session and resumed ${action.target_domain}`);
      await loadQueue();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not finish handoff", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleManualSubmit = async (
    action: BacklinkActionItem,
    data: { resultUrl: string; relAttribute: string; notes: string }
  ) => {
    setBusy(true);
    try {
      await api.completeManualBacklinkAction(action.id, {
        result_url: data.resultUrl || undefined,
        rel_attribute: data.relAttribute,
        notes: data.notes || undefined,
      });
      onNotify(`Saved link for ${action.target_domain}`);
      setMobileSheetOpen(false);
      await loadQueue();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not save submitted link", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleOmitSite = async (
    action: BacklinkActionItem,
    reason: "ip_blocked" | "broken_site" | "discarded"
  ) => {
    setBusy(true);
    try {
      if (action.domain_id) {
        await api.omitDomain(action.domain_id, {
          reason,
          notes: `Skipped from Human Tasks (#${action.id})`,
        });
      } else {
        await api.omitDomainByName({
          domain_or_url: action.target_domain,
          reason,
          notes: `Skipped from Human Tasks (#${action.id})`,
        });
      }
      onNotify(`Skipped ${action.target_domain}`);
      setMobileSheetOpen(false);
      await loadQueue();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not skip website", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleClearSession = async (domain: string) => {
    setBusy(true);
    try {
      await api.clearBacklinkSession(domain);
      onNotify(`Cleared saved cookies for ${domain}`);
      await loadQueue();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to clear saved cookies", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleApprovePending = async (action: BacklinkActionItem) => {
    setBusy(true);
    try {
      await api.approveBacklinkAction(action.id, { enqueue_execution: true });
      onNotify(`Approved ${action.target_domain} and started submission`);
      await loadQueue();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Approval failed", "error");
    } finally {
      setBusy(false);
    }
  };

  const guidePanelContent = activeItem ? (
    <VStack gap={4}>
      <HStack justify="between" align="start" gap={2} wrap="wrap">
        <VStack gap={0.5}>
          <Heading level={3}>{activeItem.target_domain}</Heading>
          <Text type="supporting" color="secondary">
            {formatFunnelLabel(activeItem.funnel)} · Updated {formatTime(activeItem.updated_at)}
          </Text>
        </VStack>
        <StatusBadge value={activeItem.status} />
      </HStack>

      {activeItem.status === "pending_approval" && (
        <Section variant="muted" padding={3}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <Text type="supporting" color="secondary" textWrap="pretty">
              This site is ready for the automated assistant once you approve it.
            </Text>
            <Button
              variant="primary"
              size="sm"
              isLoading={busy}
              label="Approve & Let Assistant Run"
              onClick={() => void handleApprovePending(activeItem)}
            />
          </HStack>
        </Section>
      )}

      <HumanActionGuide
        action={activeItem}
        targetDomain={activeItem.target_domain}
        targetUrl={activeItem.target_url}
        needsHumanReason={activeItem.needs_human_reason}
        brandKit={brandKit}
        session={
          activeItem.domain_session
            ? {
                ...activeItem.domain_session,
                logged_in_confirmed: activeItem.domain_auth_state === "logged_in",
              }
            : null
        }
        credentials={domainCreds}
        mode="workspace"
        browserEnabled={browserEnabled}
        interactiveHandoffAvailable={Boolean(
          activeItem.interactive_handoff_available ??
            stats?.browser_quota?.interactive_handoff_available
        )}
        interactiveHandoffActive={Boolean(activeItem.interactive_handoff_active)}
        busy={busy}
        onNotify={onNotify}
        onOpenLiveBrowser={(url, aid) => onOpenLiveBrowser(url, aid)}
        onResumeAutomation={() => handleResume(activeItem)}
        onStartInteractiveChrome={() => handleStartInteractiveChrome(activeItem)}
        onCompleteInteractiveChrome={() => handleCompleteInteractiveChrome(activeItem)}
        onSubmitManualResult={(data) => handleManualSubmit(activeItem, data)}
        onOmitSite={(reason) => handleOmitSite(activeItem, reason)}
        onClearDomainSession={handleClearSession}
      />
    </VStack>
  ) : null;

  return (
    <>
      <Layout
        height="auto"
        padding={0}
        header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Human Tasks</Heading>
              <Text type="supporting" color="secondary">
                Step-by-step guide for websites waiting on your login, CAPTCHA check, or manual
                submission
              </Text>
            </VStack>
            <HStack gap={2} align="center" wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                icon={<Icon icon={RefreshCw} size="xsm" />}
                label="Refresh"
                onClick={() => void loadQueue()}
              />
              {needsHumanTotal > 0 && (
                <Button
                  variant="primary"
                  size="sm"
                  icon={<Icon icon={Monitor} size="xsm" />}
                  label={`Start Guided Live Browser (${needsHumanTotal})`}
                  onClick={() =>
                    onOpenLiveBrowser("", undefined, {
                      mode: "load_human_queue",
                    })
                  }
                />
              )}
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <Section padding={4} variant="section">
            <VStack gap={4}>
              <HStack justify="between" align="center" gap={3} wrap="wrap">
                <SegmentedControl
                  label="Task queue filter"
                  size="sm"
                  value={scope}
                  onChange={(val) => setScope(val as QueueScope)}
                >
                  <SegmentedControlItem
                    value="needs_human"
                    label={`Needs your help (${needsHumanTotal})`}
                  />
                  <SegmentedControlItem
                    value="pending_approval"
                    label={`Waiting approval (${pendingApprovalTotal})`}
                  />
                  <SegmentedControlItem
                    value="failed"
                    label={`Failed / retry (${failedTotal})`}
                  />
                </SegmentedControl>

                <TextInput
                  type="search"
                  size="sm"
                  width={260}
                  label="Search websites"
                  isLabelHidden
                  placeholder="Search website or reason..."
                  startIcon={<Icon icon={Search} size="xsm" />}
                  hasClear
                  value={search}
                  onChange={setSearch}
                />
              </HStack>

              {loading && actions.length === 0 ? (
                <LoadingState text="Loading waiting tasks..." />
              ) : filteredActions.length === 0 ? (
                <EmptyState
                  icon={<Icon icon={CheckCircle2} size="lg" color="success" />}
                  title={
                    scope === "needs_human"
                      ? "Nothing is waiting on you"
                      : "No tasks in this view"
                  }
                  description={
                    scope === "needs_human"
                      ? "All automated browser steps are clear. Check Link Building to discover new websites."
                      : "Try switching filters or refreshing the list."
                  }
                  isCompact
                  actions={
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Open Link Building"
                      onClick={() => onNavigate("backlinks")}
                    />
                  }
                />
              ) : (
                <List hasDividers density="balanced" edge="flush">
                  {filteredActions.map((item) => {
                    const preview = buildHumanActionGuide({
                      action: item,
                      brandKit,
                    });
                    const isSelected = activeItem?.id === item.id;
                    return (
                      <ListItem
                        key={item.id}
                        align="first-line"
                        isSelected={isSelected}
                        label={item.target_domain}
                        startContent={
                          <StatusDot
                            variant={
                              item.status === "needs_human_action"
                                ? "warning"
                                : item.status === "failed"
                                ? "error"
                                : "neutral"
                            }
                            label={formatStatusLabel(item.status)}
                          />
                        }
                        description={
                          <Text type="supporting" color="secondary" textWrap="pretty">
                            {preview.headline} · {formatFunnelLabel(item.funnel)}
                          </Text>
                        }
                        endContent={
                          <HStack gap={1.5} align="center">
                            {item.domain_session?.has_storage_state && (
                              <Badge variant="success" label="Cookies saved" />
                            )}
                            <StatusBadge value={item.status} />
                          </HStack>
                        }
                        onClick={() => {
                          setSelectedId(item.id);
                          if (isCompactViewport) {
                            setMobileSheetOpen(true);
                          }
                        }}
                      />
                    );
                  })}
                </List>
              )}
            </VStack>
          </Section>
        </LayoutContent>
      }
        end={
          !isCompactViewport && guidePanelContent ? (
            <LayoutPanel width={500} hasDivider padding={4} isScrollable label="Step-by-step guide">
              {guidePanelContent}
            </LayoutPanel>
          ) : undefined
        }
      />
      {isCompactViewport && (
        <Sheet
          open={mobileSheetOpen && activeItem !== null}
          onOpenChange={setMobileSheetOpen}
          title={activeItem ? `Guide: ${activeItem.target_domain}` : "Task Guide"}
          widthClass="sm:max-w-xl"
        >
          {guidePanelContent}
        </Sheet>
      )}
    </>
  );
}
