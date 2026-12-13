import React, { useMemo, useState } from "react";
import {
  ColumnDef,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  OnChangeFn,
  RowSelectionState,
  SortingState,
  useReactTable,
  VisibilityState,
} from "@tanstack/react-table";
import { ArrowUpDown, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Section } from "@astryxdesign/core/Section";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableDensity,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";

interface DataTableProps<TData> {
  data: TData[];
  columns: ColumnDef<TData, unknown>[];
  searchPlaceholder?: string;
  getRowId?: (row: TData) => string;
  enableRowSelection?: boolean;
  onRowClick?: (row: TData) => void;
  toolbar?: React.ReactNode;
  renderBulkActions?: (selectedRows: TData[], clearSelection: () => void) => React.ReactNode;
  emptyMessage?: string;
  pageSize?: number;
  density?: TableDensity;
  columnVisibility?: VisibilityState;
  onColumnVisibilityChange?: OnChangeFn<VisibilityState>;
}

export function DataTable<TData>({
  data,
  columns,
  searchPlaceholder = "Filter rows...",
  getRowId,
  enableRowSelection = false,
  onRowClick,
  toolbar,
  renderBulkActions,
  emptyMessage = "No records match current filters.",
  pageSize = 20,
  density = "compact",
  columnVisibility,
  onColumnVisibilityChange,
}: DataTableProps<TData>) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [globalFilter, setGlobalFilter] = useState("");
  const [rowSelection, setRowSelection] = useState<RowSelectionState>({});

  const tableColumns = useMemo<ColumnDef<TData, unknown>[]>(() => {
    if (!enableRowSelection) return columns;
    const selectCol: ColumnDef<TData, unknown> = {
      id: "_select",
      header: ({ table }) => {
        const allSelected = table.getIsAllPageRowsSelected();
        const someSelected = table.getIsSomePageRowsSelected();
        return (
          <CheckboxInput
            label="Select all rows"
            isLabelHidden
            size="sm"
            value={allSelected ? true : someSelected ? "indeterminate" : false}
            onChange={(checked) => table.toggleAllPageRowsSelected(checked)}
          />
        );
      },
      cell: ({ row }) => (
        <StackItem onClick={(e) => e.stopPropagation()}>
          <CheckboxInput
            label="Select row"
            isLabelHidden
            size="sm"
            value={row.getIsSelected()}
            onChange={(checked) => row.toggleSelected(checked)}
          />
        </StackItem>
      ),
      enableSorting: false,
      size: 40,
    };
    return [selectCol, ...columns];
  }, [columns, enableRowSelection]);

  const table = useReactTable({
    data,
    columns: tableColumns,
    getRowId,
    state: {
      sorting,
      globalFilter,
      rowSelection,
      ...(columnVisibility !== undefined ? { columnVisibility } : {}),
    },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    onRowSelectionChange: setRowSelection,
    ...(onColumnVisibilityChange ? { onColumnVisibilityChange } : {}),
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: { pagination: { pageSize } },
  });

  const selectedRows = table.getSelectedRowModel().rows.map((r) => r.original);
  const rows = table.getRowModel().rows;

  return (
    <VStack gap={3}>
      <HStack justify="between" align="center" gap={2} wrap="wrap">
        <StackItem size="fill" className="min-w-60 max-w-96">
          <TextInput
            type="search"
            size="sm"
            label={searchPlaceholder}
            isLabelHidden
            placeholder={searchPlaceholder}
            value={globalFilter ?? ""}
            onChange={(val) => setGlobalFilter(val)}
            startIcon={<Search className="w-3.5 h-3.5" />}
            hasClear
          />
        </StackItem>

        <HStack gap={2} align="center" wrap="wrap">
          {enableRowSelection && selectedRows.length > 0 && renderBulkActions && (
            <Section variant="muted" padding={1.5}>
              <HStack gap={2} align="center" wrap="wrap">
                <Badge variant="info" label={`${selectedRows.length} selected`} />
                {renderBulkActions(selectedRows, () => setRowSelection({}))}
              </HStack>
            </Section>
          )}
          {toolbar}
        </HStack>
      </HStack>

      <ScrollableArea axis="inline" label="Table container">
        <Table density={density} dividers="rows" hasHover>
          <TableHeader>
            {table.getHeaderGroups().map((hg) => (
              <TableRow key={hg.id} isHeaderRow>
                {hg.headers.map((header) => {
                  const canSort = header.column.getCanSort();
                  return (
                    <TableHeaderCell key={header.id}>
                      {header.isPlaceholder ? null : canSort ? (
                        <Button
                          variant="ghost"
                          size="sm"
                          label={`Sort by ${String(header.column.columnDef.header ?? header.id)}`}
                          endContent={<ArrowUpDown className="w-3 h-3" />}
                          onClick={header.column.getToggleSortingHandler()}
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                        </Button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </TableHeaderCell>
                  );
                })}
              </TableRow>
            ))}
          </TableHeader>
          <TableBody>
            {rows.length === 0 ? (
              <TableRow>
                <TableCell colSpan={tableColumns.length}>
                  <EmptyState title={emptyMessage} isCompact />
                </TableCell>
              </TableRow>
            ) : (
              rows.map((row) => (
                <TableRow
                  key={row.id}
                  onClick={
                    onRowClick
                      ? (e) => {
                          const target = e.target as HTMLElement | null;
                          if (target?.closest("a, button, input, select, textarea, [role='button']")) {
                            return;
                          }
                          onRowClick(row.original);
                        }
                      : undefined
                  }
                  className={onRowClick ? "cursor-pointer" : undefined}
                >
                  {row.getVisibleCells().map((cell) => (
                    <TableCell key={cell.id}>
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </TableCell>
                  ))}
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </ScrollableArea>

      {table.getPageCount() > 1 && (
        <HStack justify="between" align="center" wrap="wrap">
          <Text type="supporting" color="secondary" hasTabularNumbers>
            Page {table.getState().pagination.pageIndex + 1} of {table.getPageCount()} (
            {table.getFilteredRowModel().rows.length} rows)
          </Text>
          <HStack gap={1.5} align="center">
            <Button
              variant="secondary"
              size="sm"
              label="Previous page"
              isDisabled={!table.getCanPreviousPage()}
              icon={<ChevronLeft className="w-3.5 h-3.5" />}
              onClick={() => table.previousPage()}
            >
              Prev
            </Button>
            <Button
              variant="secondary"
              size="sm"
              label="Next page"
              isDisabled={!table.getCanNextPage()}
              endContent={<ChevronRight className="w-3.5 h-3.5" />}
              onClick={() => table.nextPage()}
            >
              Next
            </Button>
          </HStack>
        </HStack>
      )}
    </VStack>
  );
}
