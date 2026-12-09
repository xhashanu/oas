import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { api, JobItem } from "../api/client";
import { formatTime, StatusBadge } from "../components/ui";

const JOB_STATUS_TABS = [
  "all",
  "queued",
  "running",
  "completed",
  "failed",
  "dead_letter",
  "cancelled",
] as const;

export function JobsView({
  onNotify,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  embedded?: boolean;
}) {
  const [status, setStatus] = useState("all");
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [selectedJob, setSelectedJob] = useState<JobItem | null>(null);

  const load = async () => {
    try {
      const res = await api.listJobs(status);
      setJobs(res.jobs);
      if (selectedJob) {
        const detail = await api.getJobDetail(selectedJob.id);
        setSelectedJob(detail);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load jobs", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [status]);

  const inspectJob = async (id: number) => {
    try {
      setSelectedJob(await api.getJobDetail(id));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load job logs", "error");
    }
  };

  const retry = async (id: number) => {
    try {
      await api.retryJob(id);
      onNotify(`Requeued job #${id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Retry failed", "error");
    }
  };

  const cancel = async (id: number) => {
    try {
      await api.cancelJob(id);
      onNotify(`Cancelled job #${id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Cancel failed", "error");
    }
  };

  const formattedLogs =
    selectedJob?.logs && selectedJob.logs.length > 0
      ? selectedJob.logs
          .map((log) => `[${formatTime(log.created_at)}] ${log.level.toUpperCase()} ${log.message}`)
          .join("\n")
      : "";

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        embedded ? undefined : (
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Background Jobs &amp; Workers</Heading>
                <Text type="supporting" color="secondary">
                  Inspect worker queues, retry dead-letter tasks, or review job execution logs
                </Text>
              </VStack>
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                label="Refresh jobs"
                icon={<RefreshCw className="w-3.5 h-3.5" />}
                onClick={() => void load()}
              />
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            {embedded && (
              <HStack justify="between" align="center">
                <Heading level={3}>Background Job Queue</Heading>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<RefreshCw className="w-3.5 h-3.5" />}
                  label="Refresh Jobs"
                  onClick={() => void load()}
                />
              </HStack>
            )}
            <TabList value={status} onChange={setStatus} size="sm" hasDivider>
              {JOB_STATUS_TABS.map((st) => (
                <Tab key={st} value={st} label={st} />
              ))}
            </TabList>

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
              <div className="lg:col-span-7">
                <Card padding={4} elevation="low">
                  <div style={{ overflowX: "auto" }}>
                    <Table density="compact" dividers="rows" hasHover>
                      <TableHeader>
                        <TableRow isHeaderRow>
                          <TableHeaderCell>ID</TableHeaderCell>
                          <TableHeaderCell>Type</TableHeaderCell>
                          <TableHeaderCell>Status</TableHeaderCell>
                          <TableHeaderCell>Attempts</TableHeaderCell>
                          <TableHeaderCell>Scheduled</TableHeaderCell>
                          <TableHeaderCell>Actions</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {jobs.map((j) => (
                          <TableRow
                            key={j.id}
                            onClick={() => void inspectJob(j.id)}
                            style={{ cursor: "pointer" }}
                          >
                            <TableCell>
                              <Text type="code" hasTabularNumbers>
                                #{j.id}
                              </Text>
                            </TableCell>
                            <TableCell>
                              <Text type="label">{j.job_type}</Text>
                            </TableCell>
                            <TableCell>
                              <StatusBadge value={j.status} />
                            </TableCell>
                            <TableCell>
                              <Text type="code" hasTabularNumbers>
                                {j.attempts}/{j.max_attempts}
                              </Text>
                            </TableCell>
                            <TableCell>
                              <Text type="supporting" color="secondary" hasTabularNumbers>
                                {formatTime(j.scheduled_at)}
                              </Text>
                            </TableCell>
                            <TableCell>
                              <div onClick={(e) => e.stopPropagation()}>
                                <HStack gap={1.5} wrap="nowrap">
                                  <Button
                                    variant="secondary"
                                    size="sm"
                                    label="Inspect"
                                    onClick={() => void inspectJob(j.id)}
                                  />
                                  {j.status === "queued" && (
                                    <Button
                                      variant="destructive"
                                      size="sm"
                                      label="Cancel"
                                      onClick={() => void cancel(j.id)}
                                    />
                                  )}
                                  {["failed", "dead_letter", "cancelled"].includes(j.status) && (
                                    <Button
                                      variant="primary"
                                      size="sm"
                                      label="Retry"
                                      onClick={() => void retry(j.id)}
                                    />
                                  )}
                                </HStack>
                              </div>
                            </TableCell>
                          </TableRow>
                        ))}
                        {jobs.length === 0 && (
                          <TableRow>
                            <TableCell colSpan={6}>
                              <EmptyState title="No jobs found" isCompact />
                            </TableCell>
                          </TableRow>
                        )}
                      </TableBody>
                    </Table>
                  </div>
                </Card>
              </div>

              <div className="lg:col-span-5">
                <Card padding={5} elevation="low">
                  <VStack gap={3}>
                    <Heading level={3}>
                      {selectedJob ? `Job #${selectedJob.id} Logs` : "Job Inspector"}
                    </Heading>
                    <Divider />
                    {selectedJob ? (
                      <VStack gap={3}>
                        <Section variant="muted" padding={3}>
                          <VStack gap={1}>
                            <Text type="supporting">
                              <strong>Type:</strong> {selectedJob.job_type}
                            </Text>
                            <Text type="supporting">
                              <strong>Claimed by:</strong> {selectedJob.claimed_by ?? "-"}
                            </Text>
                          </VStack>
                        </Section>

                        {selectedJob.error_message && (
                          <Banner
                            status="error"
                            container="card"
                            title="Execution Error"
                            description={selectedJob.error_message}
                          />
                        )}

                        {selectedJob.result_json && (
                          <CodeBlock
                            title="Result JSON"
                            language="json"
                            code={selectedJob.result_json}
                            hasCopyButton
                            width="100%"
                            maxHeight={200}
                          />
                        )}

                        {formattedLogs ? (
                          <CodeBlock
                            title="Execution Logs"
                            code={formattedLogs}
                            hasCopyButton
                            width="100%"
                            maxHeight={320}
                          />
                        ) : (
                          <EmptyState
                            title="No logs recorded for this job"
                            isCompact
                          />
                        )}
                      </VStack>
                    ) : (
                      <EmptyState
                        title="No Job Selected"
                        description="Click any job row or Inspect button to view logs and payload."
                        isCompact
                      />
                    )}
                  </VStack>
                </Card>
              </div>
            </div>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
