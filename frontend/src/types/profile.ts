export type HardwareProfile = "lite" | "balanced" | "performance";
export type ProfileMode = "auto" | HardwareProfile;
export type RuntimeState = "normal" | "conservative" | "protected";

export interface SystemResources {
  os: string;
  architecture: string;
  total_ram_mb: number;
  available_ram_mb: number;
  memory_pressure: "normal" | "elevated" | "critical";
  acceleration: string;
  platform_key: string;
}

export interface ProfileStatus {
  configured_mode: ProfileMode;
  recommended_profile: HardwareProfile;
  effective_profile: HardwareProfile;
  runtime_state: RuntimeState;
  reason: string;
  system: SystemResources;
  effective_settings: Record<string, unknown>;
}
