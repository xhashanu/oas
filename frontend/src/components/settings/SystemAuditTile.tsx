import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { AuditItem } from "../../api/client";
import { JobsView } from "../../views/JobsView";
import { formatTime, StatusIndicator } from "../ui";

const KEY_ROTATION_SNIPPET = `# Rotate API keys / Vault encryption without losing Vault secrets:
# 1) Prepend new Fernet key to OAS_VAULT_KEY (MultiFernet supports key rotation):
OAS_VAULT_KEY="<NEW_FERNET_KEY>,<OLD_FERNET_KEY>"
# 2) Update OAS_AGENT_KEY / OAS_DASHBOARD_PIN in .env
# 3) Restart OAS API and worker processes cleanly`;

export function SystemAuditTile({
  audit,
  components,
  onReloadAudit,
  onNotify,
}: {
  audit: AuditItem[];
  components: Record<string, unknown>;
  onReloadAudit: (scope?: string) => Promise<void>;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [actorScope, setActorScope] = useState("all");
  const [refreshingAudit, setRefreshingAudit] = useState(false);

  const lycheeComp =
    components.lychee && typeof components.lychee === "object"
      ? (components.lychee as Record<string, unknown>)
      : null;
  const browserComp =
    components.browser_use && typeof components.browser_use === "object"
      ? (components.browser_use as Record<string, unknown>)
      : null;
  const gitComp =
    components.git_repo && typeof components.git_repo === "object"
      ? (components.git_repo as Record<string, unknown>)
      : null;

  const handleAuditFilter = async (scope: string) => {
    setActorScope(scope);
    setRefreshingAudit(true);
    try {
      await onReloadAudit(scope === "all" ? undefined : scope);
    } finally {
      setRefreshingAudit(false);
    }
  };

  return (
    <VStack gap={5}>
      {/* Readiness Probes Card */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <Heading level={3}>Runtime Readiness Probes</Heading>
          <Divider />
          <Grid columns={{ minWidth: 200, max: 4 }} gap={3}>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Primary Database
                </Text>
                <StatusIndicator
                  variant={components.primary_db === "ok" ? "success" : "error"}
                  text={components.primary_db === "ok" ? "Healthy" : String(components.primary_db ?? "unknown")}
                />
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Redis Event Bus
                </Text>
                <Text type="code">{String(components.redis ?? "unknown")}</Text>
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Active Workers
                </Text>
                <Text type="large" weight="bold" hasTabularNumbers>
                  {String(components.active_workers ?? 0)}
                </Text>
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Playwright SPA Engine
                </Text>
                <Text type="code">{String(components.playwright_spa ?? "unknown")}</Text>
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Lychee Link Engine
                </Text>
                <Badge
                  variant={lycheeComp?.available ? "success" : "warning"}
                  label={lycheeComp?.available ? "Rust CLI Ready" : String(lycheeComp?.mode ?? "SafeHttp Fallback")}
                />
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Sandboxed Browser-Use
                </Text>
                <Badge
                  variant={browserComp?.available && browserComp?.enabled ? "success" : "neutral"}
                  label={`${browserComp?.driver ? String(browserComp.driver) : "auto"} · ${
                    browserComp?.llm_configured ? ".env LLM OK" : "Hermes/Manual"
                  } · ${browserComp?.enabled ? "Enabled" : "Off"}`}
                />
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Git Repo (OAS_REPO_PATH)
                </Text>
                <Badge
                  variant={gitComp?.ready ? "success" : "neutral"}
                  label={gitComp?.ready ? "Ready" : gitComp?.configured ? "Check Path" : "Unconfigured"}
                />
              </VStack>
            </Section>
            <Section variant="muted" padding={3}>
              <VStack gap={1}>
                <Text type="supporting" color="secondary">
                  Telegram Alerts
                </Text>
                <Text type="code">{String(components.telegram_alerts ?? "unconfigured")}</Text>
              </VStack>
            </Section>
          </Grid>
        </VStack>
      </Card>

      {/* Background Job Queue Monitor */}
      <JobsView embedded onNotify={onNotify} />

      {/* Immutable Security Audit Log */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={3}>Security &amp; Transactional Audit Log</Heading>
              <Text type="supporting" color="secondary">
                Immutable mutation &amp; credential access history across dashboard, API, and Hermes MCP
              </Text>
            </VStack>
            <HStack gap={2} align="center">
              <Selector
                label="Actor Filter"
                isLabelHidden
                size="sm"
                options={[
                  { value: "all", label: "All Actors" },
                  { value: "dashboard", label: "Dashboard Owner" },
                  { value: "agent:mcp", label: "Hermes MCP Agent" },
                ]}
                value={actorScope}
                onChange={(v) => void handleAuditFilter(v || "all")}
              />
              <Button
                variant="secondary"
                size="sm"
                isLoading={refreshingAudit}
                icon={<Icon icon={RefreshCw} size="xsm" />}
                label="Refresh"
                onClick={() => void handleAuditFilter(actorScope)}
              />
            </HStack>
          </HStack>
          <Divider />
          <ScrollableArea axis="both" height={420} label="Security audit log">
            <Table density="compact" dividers="rows" hasHover>
              <TableHeader>
                <TableRow isHeaderRow>
                  <TableHeaderCell>Action</TableHeaderCell>
                  <TableHeaderCell>Actor &amp; Entity</TableHeaderCell>
                  <TableHeaderCell>Timestamp</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {audit.map((a) => (
                  <TableRow key={a.id}>
                    <TableCell>
                      <Text type="label">{a.action}</Text>
                    </TableCell>
                    <TableCell>
                      <Text type="code" color="secondary">
                        {a.actor_id} · {a.entity_type} #{a.entity_id}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Text type="supporting" color="secondary" hasTabularNumbers>
                        {formatTime(a.created_at)}
                      </Text>
                    </TableCell>
                  </TableRow>
                ))}
                {audit.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={3}>
                      <EmptyState title="No matching audit events logged yet" isCompact />
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </ScrollableArea>
        </VStack>
      </Card>

      {/* Agent Key Rotation Runbook */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <Heading level={3}>Agent Key &amp; Vault Rotation Guide</Heading>
          <Text type="supporting" color="secondary">
            Zero-downtime credential rotation workflow for OAS_VAULT_KEY, OAS_AGENT_KEY, and OAS_DASHBOARD_PIN
          </Text>
          <CodeBlock code={KEY_ROTATION_SNIPPET} language="bash" />
        </VStack>
      </Card>
    </VStack>
  );
}
