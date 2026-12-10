import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch, SupplierRecord } from "@/api/client";
import { Button, Card, CardHeader, ProvenanceTag, StatePanel, StatusBadge } from "@/components/ui/primitives";

export const SuppliersInventoryPage: React.FC = () => {
  const queryClient = useQueryClient();
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [stockDraft, setStockDraft] = useState<number>(0);

  const suppliersQuery = useQuery({
    queryKey: ["suppliers"],
    queryFn: () => apiFetch<SupplierRecord[]>("/api/suppliers"),
  });

  const adjustMutation = useMutation({
    mutationFn: ({ supplierId, itemId, totalStock }: { supplierId: number; itemId: number; totalStock: number }) =>
      apiFetch(`/api/inventory/${supplierId}/${itemId}`, {
        method: "PATCH",
        body: JSON.stringify({ total_stock: totalStock, reason: "Operator inventory adjustment" }),
      }),
    onSuccess: () => {
      setEditingKey(null);
      queryClient.invalidateQueries();
    },
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Supplier & Inventory Network</h1>
        <p className="text-sm text-[var(--rg-text-secondary)]">
          Enforces invariant Available Stock = Total Stock − Reserved Stock with atomic database reservation locks.
        </p>
      </div>

      {adjustMutation.error && (
        <div role="alert" className="rounded border border-[var(--rg-status-critical)] bg-[var(--rg-status-critical-bg)] p-3 text-xs text-[var(--rg-status-critical)]">
          {adjustMutation.error.message}
        </div>
      )}

      <StatePanel loading={suppliersQuery.isLoading} error={suppliersQuery.error} empty={!suppliersQuery.data?.length}>
        <div className="space-y-4">
          {(suppliersQuery.data ?? []).map((sup) => (
            <Card key={sup.id}>
              <CardHeader
                title={`${sup.code}: ${sup.name}`}
                subtitle={`${sup.location_name} · ${sup.organisation_type.replace(/_/g, " ")} · Dispatch cap ${sup.fulfilment_capacity_per_dispatch} units`}
                action={
                  <div className="flex items-center gap-2">
                    <StatusBadge status={sup.availability_status} />
                    <ProvenanceTag source={sup.data_source} verification={sup.verification_status} />
                  </div>
                }
              />
              <div tabIndex={0} role="region" aria-label={`Inventory table for ${sup.name}`} className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--rg-accent-primary)]">
                <table className="w-full min-w-[700px] text-left text-xs">
                  <caption className="sr-only">Supplier commodity inventory stock and reservations</caption>
                  <thead className="border-b border-[var(--rg-border-default)] text-[var(--rg-text-muted)]">
                    <tr>
                      <th scope="col" className="py-2 pr-2">Code</th>
                      <th scope="col" className="py-2 pr-2">Commodity</th>
                      <th scope="col" className="py-2 pr-2">Category</th>
                      <th scope="col" className="py-2 pr-2">Total Stock</th>
                      <th scope="col" className="py-2 pr-2">Reserved</th>
                      <th scope="col" className="py-2 pr-2">Available</th>
                      <th scope="col" className="py-2 pr-2">Provenance</th>
                      <th scope="col" className="py-2">Adjust</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--rg-border-default)]">
                    {sup.inventory_items.map((inv) => {
                      const key = `${sup.id}-${inv.item_id}`;
                      const isEditing = editingKey === key;
                      return (
                        <tr key={inv.id}>
                          <td className="py-2 pr-2 font-mono">{inv.item_code}</td>
                          <td className="py-2 pr-2 font-medium">{inv.item_name}</td>
                          <td className="py-2 pr-2">{inv.category}</td>
                          <td className="py-2 pr-2 font-mono">
                            {isEditing ? (
                              <input
                                type="number"
                                min={inv.reserved_stock}
                                aria-label={`New total stock for ${inv.item_name} at ${sup.code}`}
                                className="w-20 rounded border border-[var(--rg-border-strong)] px-1.5 py-0.5"
                                value={stockDraft}
                                onChange={(e) => setStockDraft(Number(e.target.value))}
                              />
                            ) : (
                              `${inv.total_stock} ${inv.unit}`
                            )}
                          </td>
                          <td className="py-2 pr-2 font-mono text-[var(--rg-status-info)]">{inv.reserved_stock}</td>
                          <td className="py-2 pr-2 font-mono font-semibold text-[var(--rg-status-ok)]">
                            {inv.available_stock}
                          </td>
                          <td className="py-2 pr-2">
                            <ProvenanceTag source={inv.data_source} verification={inv.verification_status} />
                          </td>
                          <td className="py-2">
                            {isEditing ? (
                              <div className="flex gap-1">
                                <Button
                                  size="sm"
                                  onClick={() =>
                                    adjustMutation.mutate({
                                      supplierId: sup.id,
                                      itemId: inv.item_id,
                                      totalStock: stockDraft,
                                    })
                                  }
                                  disabled={adjustMutation.isPending}
                                >
                                  Save
                                </Button>
                                <Button size="sm" variant="ghost" onClick={() => setEditingKey(null)}>
                                  Cancel
                                </Button>
                              </div>
                            ) : (
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => {
                                  setEditingKey(key);
                                  setStockDraft(inv.total_stock);
                                }}
                              >
                                Edit Total
                              </Button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Card>
          ))}
        </div>
      </StatePanel>
    </div>
  );
};
