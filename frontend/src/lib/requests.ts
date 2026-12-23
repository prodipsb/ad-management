export type Req = {
  id: number; status: string; first_name: string; last_name: string; team: string; department: string;
  current_version: number; approved_version: number | null; created_by: string; created_at: string;
  current: { display_name: string; sam: string; upn: string; ou_dn: string } | null;
};

export const STATUS: Record<string, { label: string; tone: "gray" | "blue" | "amber" | "green" | "red" }> = {
  pending_soc: { label: "SOC review", tone: "amber" },
  pending_confirmation: { label: "Awaiting confirmation", tone: "blue" },
  pending_approval: { label: "Awaiting approval", tone: "blue" },
  approved: { label: "Approved", tone: "green" },
  rejected: { label: "Rejected", tone: "red" },
  provisioning: { label: "Provisioning", tone: "amber" },
  provisioned: { label: "Provisioned", tone: "green" },
  failed: { label: "Failed", tone: "red" },
};
