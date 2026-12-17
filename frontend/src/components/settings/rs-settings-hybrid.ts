/**
 * rs-settings-hybrid – Fork extension: settings of the Hybrid Master layer
 * (custom_components/roommind/hybrid_master). Edits one `hybridMaster` object and fires it
 * whole; the backend validates and normalizes it (hybrid_master/schema.py). Shows the last
 * decision from roommind/hybrid_master/status while the layer is on.
 */
import { html, css, nothing, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { RsSettingsBase } from "./rs-settings-base";
import type {
  HomeAssistant,
  HybridDemandGroup,
  HybridEconomicBoost,
  HybridEscalation,
  HybridMasterSettings,
  HybridHeatDay,
  HybridMasterStatus,
  HybridRadiator,
  HybridRadiatorType,
  RoomConfig,
} from "../../types";
import { localize, type TranslationKey } from "../../utils/localize";
import { formatTempLocale, tempUnit } from "../../utils/temperature";
import {
  climateInSameArea,
  roomDeviceEntities,
  usedHybridEntities,
} from "../../utils/hybrid-master";
import { numberRow } from "../shared/number-row";
import { getSelectValue } from "../../utils/events";
import "../shared/rs-field";
import "../shared/rs-info-icon";
import "../shared/rs-icon-button";
import "../shared/rs-list-row";
import "../shared/rs-segmented";

const STATUS_POLL_MS = 10000;
const NUMERIC_DOMAINS = ["sensor", "input_number"];

type EntityKey =
  | "master_thermostat"
  | "presence_entity"
  | "outdoor_temp_sensor"
  | "season_sensor"
  | "compare_entity";
type EcoEntityKey = "cop_sensor" | "electricity_price_sensor" | "gas_price_sensor";
type NumericEscalationKey = Exclude<keyof HybridEscalation, "target_mode" | "return_to_basis">;

@customElement("rs-settings-hybrid")
export class RsSettingsHybrid extends RsSettingsBase {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public hybridMaster!: HybridMasterSettings;
  /** RoomMind rooms: a device a room drives cannot be driven by Hybrid Master as well. */
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @state() private _status: HybridMasterStatus | null = null;
  @state() private _statusError = false;

  private _statusTimer?: ReturnType<typeof setInterval>;

  connectedCallback() {
    super.connectedCallback();
    void this._loadStatus();
    this._statusTimer = setInterval(() => {
      if (!document.hidden && this.hybridMaster?.enabled) void this._loadStatus();
    }, STATUS_POLL_MS);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._statusTimer);
    this._statusTimer = undefined;
  }

  private async _loadStatus() {
    try {
      this._status = await this.hass.callWS<HybridMasterStatus>({
        type: "roommind/hybrid_master/status",
      });
      this._statusError = false;
    } catch (err) {
      // eslint-disable-next-line no-console
      console.debug("[RoomMind Hybrid] status:", err);
      this._statusError = true;
    }
  }

  // ---- change helpers: every change fires the whole object ---------------------------------

  private _update(patch: Partial<HybridMasterSettings>) {
    this._fire("hybridMaster", { ...this.hybridMaster, ...patch });
  }

  private _updateEsc<K extends keyof HybridEscalation>(key: K, value: HybridEscalation[K]) {
    this._update({ escalation: { ...this.hybridMaster.escalation, [key]: value } });
  }

  private _updateEco<K extends keyof HybridEconomicBoost>(key: K, value: HybridEconomicBoost[K]) {
    this._update({ economic_boost: { ...this.hybridMaster.economic_boost, [key]: value } });
  }

  private _updateGroup(idx: number, patch: Partial<HybridDemandGroup>) {
    const groups = this.hybridMaster.demand_groups.map((g, i) =>
      i === idx ? { ...g, ...patch } : g,
    );
    this._update({ demand_groups: groups });
  }

  private _addGroup = () => {
    const names = new Set(this.hybridMaster.demand_groups.map((g) => g.name));
    let n = this.hybridMaster.demand_groups.length + 1;
    while (names.has(`group_${n}`)) n++;
    this._update({
      demand_groups: [
        ...this.hybridMaster.demand_groups,
        { name: `group_${n}`, delta: 0.5, trvs: [] },
      ],
    });
  };

  /** Climate entities not used anywhere in this config yet (each may have one role only). */
  private _freeClimate = (entity: { entity_id: string }) =>
    !usedHybridEntities(this.hybridMaster).has(entity.entity_id) &&
    !entity.entity_id.startsWith("climate.roommind");

  /** For the entities Hybrid Master writes: also not a device of a RoomMind room. */
  private _freeForWriting = (entity: { entity_id: string }) =>
    this._freeClimate(entity) && !roomDeviceEntities(this.rooms).has(entity.entity_id);

  /** TRVs in the master thermostat's area that could be master-zone TRVs (the "voorzet"). */
  private _zoneSuggestions(): string[] {
    const master = this.hybridMaster.master_thermostat;
    if (!master) return [];
    return climateInSameArea(master, this.hass.entities, this.hass.devices).filter((id) =>
      this._freeForWriting({ entity_id: id }),
    );
  }

  // ---- render -------------------------------------------------------------------------------

  render() {
    const l = this.hass.language;
    const cfg = this.hybridMaster;
    return html`
      <div class="settings-section first">
        <rs-list-row
          switch
          wrap
          .heading=${localize("hybrid.enabled", l)}
          .checked=${cfg.enabled}
          @toggle-changed=${(e: CustomEvent<boolean>) => this._update({ enabled: e.detail })}
        >
          <rs-info-icon slot="end" .text=${localize("hybrid.enabled_hint", l)}></rs-info-icon>
        </rs-list-row>
        <rs-list-row
          switch
          wrap
          .heading=${localize("hybrid.dry_run", l)}
          .secondary=${localize("hybrid.dry_run_secondary", l)}
          .checked=${cfg.dry_run}
          @toggle-changed=${(e: CustomEvent<boolean>) => this._update({ dry_run: e.detail })}
        >
          <rs-info-icon slot="end" .text=${localize("hybrid.dry_run_hint", l)}></rs-info-icon>
        </rs-list-row>
        ${
          cfg.enabled && !cfg.master_thermostat
            ? html`<p class="warn" role="status">${localize("hybrid.no_master_warning", l)}</p>`
            : nothing
        }
        ${cfg.enabled ? this._renderStatus(l) : nothing}
      </div>

      ${this._renderInstallation(l)} ${this._renderMaster(l)} ${this._renderRoomDemand(l)}
      ${this._renderGroups(l)} ${this._renderSensors(l)} ${this._renderEscalation(l)}
      ${cfg.system_mode !== "boiler_only" ? this._renderCirculation(l) : nothing}
      ${cfg.system_mode === "hybrid_heat_pump" ? this._renderEconomic(l) : nothing}
      ${this._renderRadiators(l)} ${this._renderAnalytics(l)}
    `;
  }

  private _renderStatus(l: string) {
    if (this._statusError) {
      return html`<p class="note">${localize("hybrid.status_unavailable", l)}</p>`;
    }
    const d = this._status?.decision;
    if (!this._status?.running || !d) {
      return html`<p class="note">${localize("hybrid.status_waiting", l)}</p>`;
    }
    const temp = (v: number | null | undefined) =>
      v === null || v === undefined
        ? "–"
        : `${formatTempLocale(v, this.hass)}\u00a0${tempUnit(this.hass)}`;
    const errors = d.metadata?.errors ?? [];
    const ignored = (d.metadata?.ignored_entities as string[] | undefined) ?? [];
    const circHeld = (d.metadata?.circulation_entities as string[] | undefined) ?? [];
    const demandingRooms = (d.metadata?.demanding_rooms as string[] | undefined) ?? [];
    const flowLow = Boolean(d.metadata?.circulation_flow_low);
    const circMinutes = Math.round(Number(d.metadata?.circulation_minutes_today ?? 0));
    const heatLossToday = d.metadata?.heat_loss_today as number | null | undefined;
    const heatLossYesterday = d.metadata?.heat_loss_yesterday as number | null | undefined;
    const writesToday = d.metadata?.master_writes_today as number | undefined;
    const foreign = Object.keys(
      (d.metadata?.foreign_writes as Record<string, number> | undefined) ?? {},
    );
    const belowQuorum = Boolean(d.metadata?.rooms_below_quorum);
    const notAccepting = (d.metadata?.not_accepting as string[] | undefined) ?? [];
    const notHeating = d.metadata?.circulation_heating === false;
    return html`<div class="status" role="status">
      <div class="status-head">
        <strong>${localize(d.active ? "hybrid.status_active" : "hybrid.status_idle", l)}</strong>
        ${d.metadata?.dry_run ? html`<span class="tag">${localize("hybrid.dry_run", l)}</span>` : nothing}
        ${
          d.economic_boost_active
            ? html`<span class="tag">${localize("hybrid.status_eco_boost", l)}</span>`
            : nothing
        }
      </div>
      <dl>
        <dt>${localize("hybrid.status_reason", l)}</dt>
        <dd>${this._reasonLabel(d.reason, l)}</dd>
        <dt>${localize("hybrid.status_measured", l)}</dt>
        <dd>${temp(d.metadata?.measured_temp as number | null | undefined)}</dd>
        <dt>${localize("hybrid.status_basis", l)}</dt>
        <dd>${temp(d.tado_basis)}</dd>
        <dt>${localize("hybrid.status_master_target", l)}</dt>
        <dd>${temp(d.master_target)}</dd>
        <dt>${localize("hybrid.status_highest_secondary", l)}</dt>
        <dd>${temp(d.highest_secondary_target)}</dd>
        <dt>${localize("hybrid.status_demanding_rooms", l)}</dt>
        <dd>
          ${demandingRooms.length ? demandingRooms.map((a) => this._areaName(a)).join(", ") : "–"}
        </dd>
        <dt>${localize("hybrid.status_demanding", l)}</dt>
        <dd>
          ${d.demanding_entities.length ? d.demanding_entities.map((e) => this._name(e)).join(", ") : "–"}
        </dd>
        ${
          writesToday != null
            ? html`<dt>${localize("hybrid.status_writes", l)}</dt>
                <dd>${writesToday}</dd>`
            : nothing
        }
      </dl>
      ${
        foreign.length
          ? html`<p class="warn">
              ${localize("hybrid.status_other_controller", l, {
                names: foreign.map((e) => this._name(e)).join(", "),
              })}
            </p>`
          : nothing
      }
      ${
        d.metadata?.budget_blocked
          ? html`<p class="warn">${localize("hybrid.status_budget_blocked", l)}</p>`
          : nothing
      }
      ${
        notAccepting.length
          ? html`<p class="warn">
              ${localize("hybrid.status_not_accepting", l, {
                names: notAccepting.map((e) => this._name(e)).join(", "),
              })}
            </p>`
          : nothing
      }
      ${
        d.reason === "error"
          ? html`<p class="warn">
              ${localize("hybrid.status_error", l, {
                error: String((d.metadata?.errors as string[] | undefined)?.[0] ?? ""),
              })}
            </p>`
          : nothing
      }
      ${
        belowQuorum
          ? html`<p class="note">${localize("hybrid.room_demand.below_quorum", l)}</p>`
          : nothing
      }
      ${
        ignored.length
          ? html`<p class="note">
              ${localize("hybrid.status_ignored", l, {
                names: ignored.map((e) => this._name(e)).join(", "),
              })}
            </p>`
          : nothing
      }
      ${
        this.hybridMaster.circulation.trvs.length && this.hybridMaster.system_mode !== "boiler_only"
          ? html`<p class="note">
              ${
                circHeld.length
                  ? localize("hybrid.circulation.status_open", l, {
                      name: circHeld.map((e) => this._name(e)).join(", "),
                    })
                  : localize(
                      notHeating
                        ? "hybrid.circulation.not_heating"
                        : "hybrid.circulation.status_closed",
                      l,
                    )
              }
              · ${localize("hybrid.circulation.minutes_today", l, { minutes: String(circMinutes) })}
              ${flowLow ? html`· ${localize("hybrid.circulation.flow_low", l)}` : nothing}
            </p>`
          : nothing
      }
      ${
        heatLossToday != null || heatLossYesterday != null
          ? html`<p class="note">
              ${localize("hybrid.heat_loss.status", l, {
                today: heatLossToday != null ? String(Math.round(heatLossToday)) : "–",
                yesterday: heatLossYesterday != null ? String(Math.round(heatLossYesterday)) : "–",
              })}
            </p>`
          : nothing
      }
      ${errors.length ? html`<p class="warn">${errors.join(" · ")}</p>` : nothing}
    </div>`;
  }

  // ---- Quatt (heat_source.py) ---------------------------------------------------------------

  /** Quatt entities found by the backend, only with the Quatt CiC driver. */
  private _quattEntities(): Record<string, string> {
    if (this.hybridMaster.heat_source_driver !== "quatt_cic") return {};
    return this._status?.heat_source?.entities ?? {};
  }

  /** Unit of the Quatt flow sensor; the minimum flow is compared in that unit. */
  private _flowUnit(): string {
    const eid = this._quattEntities().flow_rate;
    return ((eid && this.hass.states[eid]?.attributes?.unit_of_measurement) as string) || "l/h";
  }

  private _quattLinked(): boolean {
    return Object.keys(this._quattEntities()).length > 0;
  }

  private _renderQuatt(l: string) {
    if (this.hybridMaster.heat_source_driver !== "quatt_cic") return nothing;
    if (!this._quattLinked()) {
      return html`<p class="note">${localize("hybrid.quatt.not_found", l)}</p>`;
    }
    const r = this._status?.heat_source?.reading;
    const count = Object.keys(this._quattEntities()).length;
    const starts = this._status?.decision?.metadata?.heat_pump_starts_today as
      number | null | undefined;
    const temp = (v: number | null | undefined) =>
      v == null ? "–" : `${formatTempLocale(v, this.hass)}\u00a0${tempUnit(this.hass)}`;
    const watt = (v: number | null | undefined) => (v == null ? "–" : `${Math.round(v)}\u00a0W`);
    const modeKey = `hybrid.quatt.mode.${r?.mode_name ?? "unknown"}` as TranslationKey;
    const modeText =
      localize(modeKey, l) === modeKey ? (r?.mode_name ?? "–") : localize(modeKey, l);
    return html`<div class="status quatt" role="status">
      <div class="status-head">
        <strong>${localize("hybrid.quatt.linked", l, { count: String(count) })}</strong>
      </div>
      ${
        r
          ? html`<dl>
              <dt>${localize("hybrid.quatt.mode", l)}</dt>
              <dd>${modeText}</dd>
              <dt>${localize("hybrid.quatt.supply_return", l)}</dt>
              <dd>${temp(r.supply_temp)} / ${temp(r.return_temp)}</dd>
              <dt>${localize("hybrid.quatt.heat_power", l)}</dt>
              <dd>${watt(r.heat_power)} + ${watt(r.boiler_heat_power)}</dd>
              <dt>${localize("hybrid.quatt.cop", l)}</dt>
              <dd>
                ${r.cop == null ? "–" : r.cop.toFixed(1)}
                ${r.carnot_pct == null ? nothing : html`(${r.carnot_pct} % Carnot)`}
              </dd>
              <dt>${localize("hybrid.quatt.flow", l)}</dt>
              <dd>
                ${r.flow_rate == null ? "–" : `${Math.round(r.flow_rate)}\u00a0${this._flowUnit()}`}
              </dd>
              ${
                starts != null
                  ? html`<dt>${localize("hybrid.quatt.starts_today", l)}</dt>
                      <dd>${starts}</dd>`
                  : nothing
              }
            </dl>`
          : nothing
      }
      ${this._renderYesterday(l)}
    </div>`;
  }

  /** Yesterday's figures and health notes (heat_source.py). */
  private _renderYesterday(l: string) {
    const day = this._status?.decision?.metadata?.heat_day_yesterday as
      HybridHeatDay | null | undefined;
    if (!day) return nothing;
    const num = (v: number | null | undefined, digits = 1) => (v == null ? "–" : v.toFixed(digits));
    return html`<p class="note">
        ${localize("hybrid.quatt.yesterday", l, {
          hp: num(day.hp_kwh),
          boiler: num(day.boiler_kwh),
          share: day.boiler_share == null ? "–" : String(day.boiler_share),
          cop: num(day.cop),
          starts: String(day.starts),
          run: num(day.avg_run_min, 0),
        })}
        ${
          day.carnot_pct == null
            ? nothing
            : html`·
              ${localize("hybrid.quatt.carnot_yesterday", l, { pct: String(day.carnot_pct) })}`
        }
      </p>
      ${day.health.map(
        (note) =>
          html`<p class="warn">${localize(`hybrid.quatt.health.${note}` as TranslationKey, l)}</p>`,
      )}`;
  }

  /** "Empty: taken from the Quatt (<name>)" under a picker whose value Quatt can supply. */
  private _quattFallbackNote(role: string, value: string | null, l: string) {
    const eid = this._quattEntities()[role];
    if (!eid || value) return nothing;
    return html`<p class="note">
      ${localize("hybrid.quatt.fallback", l, { name: this._name(eid) })}
    </p>`;
  }

  private _renderZoneSuggestions(l: string) {
    const suggestions = this._zoneSuggestions();
    if (!suggestions.length) return nothing;
    const add = (ids: string[]) =>
      this._update({ master_zone_trvs: [...this.hybridMaster.master_zone_trvs, ...ids] });
    return html`<div class="suggestions">
      <p class="note">${localize("hybrid.zone_suggestions", l)}</p>
      ${suggestions.map(
        (id) =>
          html`<rs-list-row
            clickable
            plain-icon
            variant="primary"
            icon="mdi:plus"
            .heading=${this._name(id)}
            @row-click=${() => add([id])}
          ></rs-list-row>`,
      )}
      ${
        suggestions.length > 1
          ? html`<rs-list-row
              clickable
              plain-icon
              variant="primary"
              icon="mdi:playlist-plus"
              .heading=${localize("hybrid.zone_suggestions_all", l)}
              @row-click=${() => add(suggestions)}
            ></rs-list-row>`
          : nothing
      }
    </div>`;
  }

  private _reasonLabel(reason: string, l: string): string {
    const key = `hybrid.reason.${reason}` as TranslationKey;
    const text = localize(key, l);
    return text === key ? reason : text;
  }

  private _renderInstallation(l: string) {
    const cfg = this.hybridMaster;
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_installation", l)}</h3>
      <div class="stack">
        <rs-field
          .label=${localize("hybrid.system_mode", l)}
          .info=${localize("hybrid.system_mode_hint", l)}
        >
          <rs-segmented
            wrap
            .label=${localize("hybrid.system_mode", l)}
            .options=${[
              {
                value: "hybrid_heat_pump",
                label: localize("hybrid.mode_hybrid", l),
                icon: "mdi:heat-pump",
              },
              {
                value: "heat_pump_only",
                label: localize("hybrid.mode_hp_only", l),
                icon: "mdi:heat-pump-outline",
              },
              {
                value: "boiler_only",
                label: localize("hybrid.mode_boiler", l),
                icon: "mdi:fire",
                // A Quatt is a heat pump: boiler only does not apply.
                disabled: cfg.heat_source_driver === "quatt_cic" && this._quattLinked(),
              },
            ]}
            .value=${cfg.system_mode}
            @value-changed=${(e: CustomEvent<{ value: string }>) =>
              e.detail.value !== cfg.system_mode &&
              this._update({ system_mode: e.detail.value as HybridMasterSettings["system_mode"] })}
          ></rs-segmented>
        </rs-field>
        <rs-field .label=${localize("hybrid.driver", l)} .info=${localize("hybrid.driver_hint", l)}>
          <rs-segmented
            wrap
            .label=${localize("hybrid.driver", l)}
            .options=${[
              { value: "quatt_cic", label: "Quatt CiC" },
              { value: "openquatt", label: "OpenQuatt" },
              { value: "generic", label: localize("hybrid.driver_generic", l) },
            ]}
            .value=${cfg.heat_source_driver}
            @value-changed=${(e: CustomEvent<{ value: string }>) => {
              if (e.detail.value === cfg.heat_source_driver) return;
              this._update({
                heat_source_driver: e.detail.value as HybridMasterSettings["heat_source_driver"],
              });
              // After the (debounced) save the backend looks for the Quatt entities again.
              setTimeout(() => void this._loadStatus(), 1500);
            }}
          ></rs-segmented>
        </rs-field>
      </div>
      ${
        cfg.heat_source_driver === "quatt_cic" && this._quattLinked()
          ? html`<p class="note">${localize("hybrid.quatt.boiler_only_disabled", l)}</p>`
          : nothing
      }
      ${
        cfg.system_mode === "boiler_only" &&
        cfg.heat_source_driver === "quatt_cic" &&
        this._quattLinked()
          ? html`<p class="warn">${localize("hybrid.quatt.boiler_only_selected", l)}</p>`
          : nothing
      }
      ${this._renderQuatt(l)}
      ${
        cfg.system_mode !== "boiler_only"
          ? numberRow({
              hass: this.hass,
              label: localize("hybrid.hp_capacity", l),
              info: localize("hybrid.hp_capacity_hint", l),
              unit: "kW",
              min: 0.5,
              max: 50,
              step: 0.5,
              value: cfg.heat_pump_capacity_kw,
              onChange: (v) => this._update({ heat_pump_capacity_kw: v }),
            })
          : nothing
      }
    </div>`;
  }

  private _renderMaster(l: string) {
    const cfg = this.hybridMaster;
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_master", l)}</h3>
      <div class="stack">
        ${this._entityPicker(l, "master_thermostat", "hybrid.master_thermostat", "hybrid.master_thermostat_hint", ["climate"], this._freeForWritingOrSelf(cfg.master_thermostat))}
        <rs-field
          .label=${localize("hybrid.master_zone_trvs", l)}
          .info=${localize("hybrid.master_zone_trvs_hint", l)}
        >
          ${this._entityList(
            l,
            cfg.master_zone_trvs,
            (list) => this._update({ master_zone_trvs: list }),
            "hybrid.add_trv",
            this._freeForWriting,
          )}
          ${this._renderZoneSuggestions(l)}
        </rs-field>
      </div>
    </div>`;
  }

  private _renderGroups(l: string) {
    const groups = this.hybridMaster.demand_groups;
    return html`<div class="settings-section">
      <h3 class="section-title">
        ${localize("hybrid.section_groups", l)}
        <rs-info-icon .text=${localize("hybrid.groups_hint", l)}></rs-info-icon>
      </h3>
      ${groups.map(
        (g, idx) =>
          html`<div class="group-card">
            <div class="group-head">
              <ha-textfield
                .value=${g.name}
                .label=${localize("hybrid.group_name", l)}
                @change=${(e: Event) => {
                  const input = e.target as HTMLInputElement;
                  const name = input.value.trim();
                  const taken = groups.some((o, i) => i !== idx && o.name === name);
                  if (!name || taken) {
                    input.value = g.name; // empty or duplicate names are refused by the backend
                    return;
                  }
                  if (name !== g.name) this._updateGroup(idx, { name });
                }}
              ></ha-textfield>
              <rs-icon-button
                icon="mdi:delete-outline"
                .label=${localize("hybrid.remove_group", l, { name: g.name })}
                @click=${() => this._update({ demand_groups: groups.filter((_, i) => i !== idx) })}
              ></rs-icon-button>
            </div>
            ${numberRow({
              hass: this.hass,
              label: localize("hybrid.group_delta", l),
              info: localize("hybrid.group_delta_hint", l),
              kind: "temperature-delta",
              min: 0,
              max: 5,
              step: 0.1,
              value: g.delta,
              onChange: (v) => this._updateGroup(idx, { delta: v }),
            })}
            ${this._entityList(l, g.trvs, (list) => this._updateGroup(idx, { trvs: list }), "hybrid.add_trv")}
          </div>`,
      )}
      <rs-list-row
        clickable
        plain-icon
        variant="primary"
        icon="mdi:plus"
        .heading=${localize("hybrid.add_group", l)}
        .secondary=${groups.length ? "" : localize("hybrid.no_groups", l)}
        @row-click=${this._addGroup}
      ></rs-list-row>
    </div>`;
  }

  // ---- demand from RoomMind rooms (room_demand.py) -----------------------------------------

  private _updateRoomDemand(patch: Partial<HybridMasterSettings["room_demand"]>) {
    this._update({ room_demand: { ...this.hybridMaster.room_demand, ...patch } });
  }

  private _areaName(areaId: string): string {
    return this.hass.areas?.[areaId]?.name ?? areaId;
  }

  /** RoomMind rooms with TRVs: those can ask Hybrid Master for heat. */
  private _roomsWithTrvs(): string[] {
    return Object.entries(this.rooms)
      .filter(([, room]) => (room.devices ?? []).some((d) => d.type === "trv"))
      .map(([areaId]) => areaId)
      .sort((a, b) => this._areaName(a).localeCompare(this._areaName(b)));
  }

  private _renderRoomDemand(l: string) {
    const rd = this.hybridMaster.room_demand;
    const rooms = this._roomsWithTrvs();
    return html`<div class="settings-section">
      <h3 class="section-title">
        ${localize("hybrid.section_room_demand", l)}
        <rs-info-icon .text=${localize("hybrid.room_demand.hint", l)}></rs-info-icon>
      </h3>
      <rs-list-row
        switch
        wrap
        .heading=${localize("hybrid.room_demand.enabled", l)}
        .secondary=${localize("hybrid.room_demand.enabled_secondary", l)}
        .checked=${rd.enabled}
        @toggle-changed=${(e: CustomEvent<boolean>) => this._updateRoomDemand({ enabled: e.detail })}
      ></rs-list-row>
      ${
        rd.enabled
          ? html`${numberRow({
              hass: this.hass,
              label: localize("hybrid.room_demand.min_power", l),
              info: localize("hybrid.room_demand.min_power_hint", l),
              unit: "%",
              min: 0,
              max: 100,
              step: 5,
              value: rd.min_power,
              onChange: (v) => this._updateRoomDemand({ min_power: v }),
            })}
            ${numberRow({
              hass: this.hass,
              label: localize("hybrid.room_demand.min_rooms", l),
              info: localize("hybrid.room_demand.min_rooms_hint", l),
              min: 1,
              max: 10,
              value: rd.min_rooms,
              onChange: (v) => this._updateRoomDemand({ min_rooms: v }),
            })}
            ${numberRow({
              hass: this.hass,
              label: localize("hybrid.room_demand.min_total_power", l),
              info: localize("hybrid.room_demand.min_total_power_hint", l),
              unit: "%",
              min: 0,
              max: 1000,
              step: 10,
              value: rd.min_total_power,
              onChange: (v) => this._updateRoomDemand({ min_total_power: v }),
            })}
            ${
              rooms.length
                ? rooms.map(
                    (areaId) =>
                      html`<rs-list-row
                        switch
                        .heading=${this._areaName(areaId)}
                        .checked=${!rd.exclude_rooms.includes(areaId)}
                        @toggle-changed=${(e: CustomEvent<boolean>) =>
                          this._updateRoomDemand({
                            exclude_rooms: e.detail
                              ? rd.exclude_rooms.filter((a) => a !== areaId)
                              : [...rd.exclude_rooms, areaId],
                          })}
                      ></rs-list-row>`,
                  )
                : html`<p class="note">${localize("hybrid.room_demand.no_rooms", l)}</p>`
            }`
          : nothing
      }
    </div>`;
  }

  // ---- radiators per TRV (radiators.py), optional ------------------------------------------

  private _radiator(entityId: string): HybridRadiator | undefined {
    return this.hybridMaster.radiators.find((r) => r.entity_id === entityId);
  }

  private _setRadiator(entityId: string, patch: Partial<HybridRadiator> | null) {
    const others = this.hybridMaster.radiators.filter((r) => r.entity_id !== entityId);
    if (patch === null) {
      this._update({ radiators: others });
      return;
    }
    const current: HybridRadiator = this._radiator(entityId) ?? {
      entity_id: entityId,
      type: "22",
      length_cm: 100,
      height_mm: 600,
      rated_w: null,
    };
    this._update({ radiators: [...others, { ...current, ...patch }] });
  }

  private _renderRadiatorRow(entityId: string, roomName: string, l: string) {
    const rad = this._radiator(entityId);
    const panel = rad && ["11", "21", "22", "33"].includes(rad.type);
    const types: [string, TranslationKey][] = [
      ["", "hybrid.radiators.type_unknown"],
      ["11", "hybrid.radiators.type_11"],
      ["21", "hybrid.radiators.type_21"],
      ["22", "hybrid.radiators.type_22"],
      ["33", "hybrid.radiators.type_33"],
      ["convector", "hybrid.radiators.type_convector"],
      ["floor", "hybrid.radiators.type_floor"],
    ];
    return html`<div class="radiator">
      <rs-field .label=${`${roomName} · ${this._name(entityId)}`}>
        <ha-select
          .label=${localize("hybrid.radiators.type", l)}
          .value=${rad?.type ?? ""}
          @selected=${(e: Event) => {
            const v = getSelectValue(e) ?? "";
            if (v === (rad?.type ?? "")) return;
            this._setRadiator(entityId, v ? { type: v as HybridRadiatorType } : null);
          }}
          @closed=${(e: Event) => e.stopPropagation()}
          fixedMenuPosition
        >
          ${types.map(([v, key]) => html`<ha-list-item value=${v}>${localize(key, l)}</ha-list-item>`)}
        </ha-select>
      </rs-field>
      ${
        panel
          ? html`${numberRow({
              hass: this.hass,
              label: localize("hybrid.radiators.length", l),
              unit: "cm",
              min: 20,
              max: 400,
              step: 10,
              value: rad.length_cm ?? 100,
              onChange: (v) => this._setRadiator(entityId, { length_cm: v }),
            })}
            ${numberRow({
              hass: this.hass,
              label: localize("hybrid.radiators.height", l),
              unit: "mm",
              min: 200,
              max: 2000,
              step: 100,
              value: rad.height_mm ?? 600,
              onChange: (v) => this._setRadiator(entityId, { height_mm: v }),
            })}`
          : nothing
      }
      ${
        rad && rad.type !== "floor"
          ? numberRow({
              hass: this.hass,
              label: localize("hybrid.radiators.rated_w", l),
              info: localize("hybrid.radiators.rated_w_hint", l),
              unit: "W",
              min: 0,
              max: 10000,
              step: 50,
              value: rad.rated_w ?? 0,
              onChange: (v) => this._setRadiator(entityId, { rated_w: v >= 50 ? v : null }),
            })
          : nothing
      }
    </div>`;
  }

  private _renderRadiators(l: string) {
    const rows = this._roomsWithTrvs().flatMap((areaId) =>
      (this.rooms[areaId]?.devices ?? [])
        .filter((d) => d.type === "trv")
        .map((d) => this._renderRadiatorRow(d.entity_id, this._areaName(areaId), l)),
    );
    return html`<div class="settings-section">
      <h3 class="section-title">
        ${localize("hybrid.section_radiators", l)}
        <rs-info-icon .text=${localize("hybrid.radiators.hint", l)}></rs-info-icon>
      </h3>
      <p class="note">${localize("hybrid.radiators.intro", l)}</p>
      ${rows.length ? rows : html`<p class="note">${localize("hybrid.room_demand.no_rooms", l)}</p>`}
    </div>`;
  }

  /** Candidates for circulation: any free climate entity, demand-group TRVs and room TRVs included. */
  private _freeForCirculation = (entity: { entity_id: string }) => {
    const id = entity.entity_id;
    const cfg = this.hybridMaster;
    return (
      id !== cfg.master_thermostat &&
      !cfg.master_zone_trvs.includes(id) &&
      !cfg.circulation.trvs.includes(id) &&
      !id.startsWith("climate.roommind")
    );
  };

  private _updateCirculation(patch: Partial<HybridMasterSettings["circulation"]>) {
    this._update({ circulation: { ...this.hybridMaster.circulation, ...patch } });
  }

  private _renderCirculation(l: string) {
    const circ = this.hybridMaster.circulation;
    const minutes = localize("hybrid.unit_minutes", l);
    return html`<div class="settings-section">
      <h3 class="section-title">
        ${localize("hybrid.section_circulation", l)}
        <rs-info-icon .text=${localize("hybrid.circulation.hint", l)}></rs-info-icon>
      </h3>
      <p class="note">${localize("hybrid.circulation.intro", l)}</p>
      ${
        !circ.trvs.length
          ? html`<p class="warn">${localize("hybrid.circulation.required", l)}</p>`
          : circ.trvs.length < circ.min_open
            ? html`<p class="warn">
                ${localize("hybrid.circulation.too_few", l, { count: String(circ.min_open) })}
              </p>`
            : nothing
      }
      ${this._entityList(
        l,
        circ.trvs,
        (list) => this._updateCirculation({ trvs: list }),
        "hybrid.add_trv",
        this._freeForCirculation,
      )}
      ${numberRow({
        hass: this.hass,
        label: localize("hybrid.circulation.min_open", l),
        info: localize("hybrid.circulation.min_open_hint", l),
        min: 1,
        max: 5,
        value: circ.min_open,
        onChange: (v) => this._updateCirculation({ min_open: v }),
      })}
      <rs-list-row
        switch
        wrap
        .heading=${localize("hybrid.circulation.only_while_heating", l)}
        .checked=${circ.only_while_heating}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._updateCirculation({ only_while_heating: e.detail })}
      >
        <rs-info-icon
          slot="end"
          .text=${localize("hybrid.circulation.only_while_heating_hint", l)}
        ></rs-info-icon>
      </rs-list-row>
      <rs-list-row
        switch
        wrap
        .heading=${localize("hybrid.circulation.prefer_cold_rooms", l)}
        .checked=${circ.prefer_cold_rooms}
        @toggle-changed=${(e: CustomEvent<boolean>) =>
          this._updateCirculation({ prefer_cold_rooms: e.detail })}
      >
        <rs-info-icon
          slot="end"
          .text=${localize("hybrid.circulation.prefer_cold_rooms_hint", l)}
        ></rs-info-icon>
      </rs-list-row>
      ${numberRow({
        hass: this.hass,
        label: localize("hybrid.circulation.open_setpoint", l),
        info: localize("hybrid.circulation.open_setpoint_hint", l),
        unit: "°C",
        min: 0,
        max: 35,
        step: 0.5,
        value: circ.open_setpoint ?? 0,
        onChange: (v) => this._updateCirculation({ open_setpoint: v >= 15 ? v : null }),
      })}
      ${
        this._quattEntities().flow_rate
          ? numberRow({
              hass: this.hass,
              label: localize("hybrid.circulation.min_flow", l),
              info: localize("hybrid.circulation.min_flow_hint", l),
              unit: this._flowUnit(),
              min: 0,
              max: 3000,
              step: 50,
              value: circ.min_flow_lph,
              onChange: (v) => this._updateCirculation({ min_flow_lph: v }),
            })
          : nothing
      }
      ${
        circ.trvs.length
          ? html`${numberRow({
              hass: this.hass,
              label: localize("hybrid.circulation.open_delay", l),
              info: localize("hybrid.circulation.open_delay_hint", l),
              unit: minutes,
              min: 0,
              max: 60,
              value: circ.open_delay_minutes,
              onChange: (v) => this._updateCirculation({ open_delay_minutes: v }),
            })}
            ${numberRow({
              hass: this.hass,
              label: localize("hybrid.circulation.close_delay", l),
              info: localize("hybrid.circulation.close_delay_hint", l),
              unit: minutes,
              min: 0,
              max: 60,
              value: circ.close_delay_minutes,
              onChange: (v) => this._updateCirculation({ close_delay_minutes: v }),
            })}`
          : nothing
      }
    </div>`;
  }

  private _renderAnalytics(l: string) {
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_analytics", l)}</h3>
      <p class="note">${localize("hybrid.analytics_intro", l)}</p>
      <div class="stack">
        ${this._entityPicker(
          l,
          "compare_entity",
          "hybrid.compare_entity",
          "hybrid.compare_entity_hint",
          NUMERIC_DOMAINS,
        )}
      </div>
    </div>`;
  }

  private _renderSensors(l: string) {
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_sensors", l)}</h3>
      <div class="stack">
        ${this._entityPicker(l, "presence_entity", "hybrid.presence_entity", "hybrid.presence_entity_hint", ["person", "device_tracker", "binary_sensor", "input_boolean", "group"])}
        ${this._entityPicker(l, "outdoor_temp_sensor", "hybrid.outdoor_temp_sensor", "hybrid.outdoor_temp_sensor_hint", NUMERIC_DOMAINS)}
        ${this._quattFallbackNote("outdoor_temp", this.hybridMaster.outdoor_temp_sensor, l)}
        ${this._entityPicker(l, "season_sensor", "hybrid.season_sensor", "hybrid.season_sensor_hint", ["sensor", "input_select", "select"])}
      </div>
    </div>`;
  }

  private _renderEscalation(l: string) {
    const esc = this.hybridMaster.escalation;
    const minutes = localize("hybrid.unit_minutes", l);
    const row = (
      key: NumericEscalationKey,
      min: number,
      max: number,
      opts: { kind?: "temperature" | "temperature-delta"; step?: number; unit?: string } = {},
    ) =>
      numberRow({
        hass: this.hass,
        label: localize(`hybrid.esc.${key}` as TranslationKey, l),
        info: localize(`hybrid.esc.${key}_hint` as TranslationKey, l),
        min,
        max,
        value: esc[key],
        ...opts,
        onChange: (v) => this._updateEsc(key, v),
      });
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_escalation", l)}</h3>
      <rs-field
        .label=${localize("hybrid.esc.target_mode", l)}
        .info=${localize("hybrid.esc.target_mode_hint", l)}
      >
        <rs-segmented
          wrap
          .label=${localize("hybrid.esc.target_mode", l)}
          .options=${[
            {
              value: "measured_step",
              label: localize("hybrid.esc.mode_measured", l),
              icon: "mdi:thermometer-chevron-up",
            },
            {
              value: "basis_step",
              label: localize("hybrid.esc.mode_basis", l),
              icon: "mdi:stairs-up",
            },
          ]}
          .value=${esc.target_mode}
          @value-changed=${(e: CustomEvent<{ value: string }>) =>
            e.detail.value !== esc.target_mode &&
            this._updateEsc("target_mode", e.detail.value as HybridEscalation["target_mode"])}
        ></rs-segmented>
      </rs-field>
      <rs-list-row
        switch
        wrap
        .heading=${localize("hybrid.esc.return_to_basis", l)}
        .checked=${esc.return_to_basis}
        @toggle-changed=${(e: CustomEvent<boolean>) => this._updateEsc("return_to_basis", e.detail)}
      >
        <rs-info-icon
          slot="end"
          .text=${localize("hybrid.esc.return_to_basis_hint", l)}
        ></rs-info-icon>
      </rs-list-row>
      ${row("min_secondary_target", 5, 30, { kind: "temperature" })}
      ${row("max_room_target", 15, 35, { kind: "temperature" })}
      ${row("max_master_target", 10, 30, { kind: "temperature" })}
      ${row("max_offset_above_basis", 0, 10, { kind: "temperature-delta" })}
      ${row("base_step", 0.1, 3, { kind: "temperature-delta", step: 0.1 })}
      ${row("boost_step", 0.1, 5, { kind: "temperature-delta", step: 0.1 })}
      ${row("frost_temp_threshold", -20, 10, { kind: "temperature" })}
      ${row("frost_boost_delay_minutes", 0, 480, { unit: minutes, step: 5 })}
      ${row("winter_boost_delay_minutes", 0, 480, { unit: minutes, step: 5 })}
      ${row("min_change_minutes", 0, 60, { unit: minutes })}
      ${row("max_master_writes_per_day", 0, 1000, { step: 10 })}
      ${row("debounce_start_minutes", 0, 120, { unit: minutes })}
      ${row("debounce_stop_minutes", 0, 120, { unit: minutes })}
      ${
        this.hybridMaster.presence_entity
          ? html`${row("presence_home_delay_minutes", 0, 120, { unit: minutes })}
            ${row("presence_away_delay_minutes", 0, 120, { unit: minutes })}`
          : nothing
      }
    </div>`;
  }

  private _renderEconomic(l: string) {
    const eco = this.hybridMaster.economic_boost;
    return html`<div class="settings-section">
      <h3 class="section-title">${localize("hybrid.section_economic", l)}</h3>
      <rs-list-row
        switch
        wrap
        .heading=${localize("hybrid.eco.enabled", l)}
        .checked=${eco.enabled}
        @toggle-changed=${(e: CustomEvent<boolean>) => this._updateEco("enabled", e.detail)}
      >
        <rs-info-icon slot="end" .text=${localize("hybrid.eco.enabled_hint", l)}></rs-info-icon>
      </rs-list-row>
      ${
        eco.enabled
          ? html`
              <div class="stack">
                ${this._ecoPicker(l, "cop_sensor", "hybrid.eco.cop_sensor", "hybrid.eco.cop_sensor_hint")}
                ${this._ecoPicker(l, "electricity_price_sensor", "hybrid.eco.electricity_price_sensor", "hybrid.eco.electricity_price_sensor_hint")}
                ${this._ecoPicker(l, "gas_price_sensor", "hybrid.eco.gas_price_sensor", "hybrid.eco.gas_price_sensor_hint")}
                <rs-field .label=${localize("hybrid.eco.gas_price_unit", l)}>
                  <rs-segmented
                    .label=${localize("hybrid.eco.gas_price_unit", l)}
                    .options=${[
                      { value: "eur_per_m3", label: "€/m³" },
                      { value: "eur_per_kwh", label: "€/kWh" },
                    ]}
                    .value=${eco.gas_price_unit}
                    @value-changed=${(e: CustomEvent<{ value: string }>) =>
                      e.detail.value !== eco.gas_price_unit &&
                      this._updateEco(
                        "gas_price_unit",
                        e.detail.value as HybridEconomicBoost["gas_price_unit"],
                      )}
                  ></rs-segmented>
                </rs-field>
              </div>
              ${numberRow({
                hass: this.hass,
                label: localize("hybrid.eco.min_cop_threshold", l),
                info: localize("hybrid.eco.min_cop_threshold_hint", l),
                min: 1,
                max: 10,
                step: 0.1,
                value: eco.min_cop_threshold,
                onChange: (v) => this._updateEco("min_cop_threshold", v),
              })}
              ${numberRow({
                hass: this.hass,
                label: localize("hybrid.eco.cop_hysteresis", l),
                info: localize("hybrid.eco.cop_hysteresis_hint", l),
                min: 0,
                max: 2,
                step: 0.1,
                value: eco.cop_hysteresis,
                onChange: (v) => this._updateEco("cop_hysteresis", v),
              })}
              ${
                eco.gas_price_unit === "eur_per_m3"
                  ? numberRow({
                      hass: this.hass,
                      label: localize("hybrid.eco.gas_kwh_per_m3", l),
                      info: localize("hybrid.eco.gas_kwh_per_m3_hint", l),
                      unit: "kWh/m³",
                      min: 5,
                      max: 15,
                      step: 0.01,
                      value: eco.gas_kwh_per_m3,
                      onChange: (v) => this._updateEco("gas_kwh_per_m3", v),
                    })
                  : nothing
              }
              ${numberRow({
                hass: this.hass,
                label: localize("hybrid.eco.boiler_efficiency", l),
                info: localize("hybrid.eco.boiler_efficiency_hint", l),
                unit: "%",
                min: 50,
                max: 110,
                value: Math.round(eco.boiler_efficiency * 100),
                onChange: (v) => this._updateEco("boiler_efficiency", v / 100),
              })}
              <rs-list-row
                switch
                wrap
                .heading=${localize("hybrid.eco.limit_target", l)}
                .checked=${eco.max_economic_boost_target !== null}
                @toggle-changed=${(e: CustomEvent<boolean>) =>
                  this._updateEco(
                    "max_economic_boost_target",
                    e.detail ? this.hybridMaster.escalation.max_master_target : null,
                  )}
              >
                <rs-info-icon
                  slot="end"
                  .text=${localize("hybrid.eco.limit_target_hint", l)}
                ></rs-info-icon>
              </rs-list-row>
              ${
                eco.max_economic_boost_target !== null
                  ? numberRow({
                      hass: this.hass,
                      label: localize("hybrid.eco.max_economic_boost_target", l),
                      kind: "temperature",
                      min: 10,
                      max: 30,
                      value: eco.max_economic_boost_target,
                      onChange: (v) => this._updateEco("max_economic_boost_target", v),
                    })
                  : nothing
              }
            `
          : nothing
      }
    </div>`;
  }

  // ---- building blocks ----------------------------------------------------------------------

  private _freeForWritingOrSelf(self: string | null) {
    return (entity: { entity_id: string }) =>
      entity.entity_id === self || this._freeForWriting(entity);
  }

  private _entityPicker(
    l: string,
    key: EntityKey,
    label: TranslationKey,
    info: TranslationKey,
    domains: string[],
    filter?: (entity: { entity_id: string }) => boolean,
  ): TemplateResult {
    const value = this.hybridMaster[key] ?? "";
    return html`<rs-field .info=${localize(info, l)}>
      <ha-entity-picker
        .hass=${this.hass}
        .value=${value}
        .includeDomains=${domains}
        .entityFilter=${filter}
        .label=${localize(label, l)}
        @value-changed=${(e: CustomEvent) => {
          const v = (e.detail?.value as string) || null;
          if (v !== (this.hybridMaster[key] ?? null)) this._update({ [key]: v });
        }}
      ></ha-entity-picker>
    </rs-field>`;
  }

  private _ecoPicker(l: string, key: EcoEntityKey, label: TranslationKey, info: TranslationKey) {
    const value = this.hybridMaster.economic_boost[key] ?? "";
    const role = {
      cop_sensor: "cop",
      electricity_price_sensor: "electricity_price",
      gas_price_sensor: "gas_price",
    }[key];
    return html`${this._ecoPickerField(l, key, label, info, value)}${this._quattFallbackNote(role, value || null, l)}`;
  }

  private _ecoPickerField(
    l: string,
    key: EcoEntityKey,
    label: TranslationKey,
    info: TranslationKey,
    value: string,
  ) {
    return html`<rs-field .info=${localize(info, l)}>
      <ha-entity-picker
        .hass=${this.hass}
        .value=${value}
        .includeDomains=${NUMERIC_DOMAINS}
        .label=${localize(label, l)}
        @value-changed=${(e: CustomEvent) => {
          const v = (e.detail?.value as string) || null;
          if (v !== (this.hybridMaster.economic_boost[key] ?? null)) this._updateEco(key, v);
        }}
      ></ha-entity-picker>
    </rs-field>`;
  }

  /** Chips for a list of climate entities plus a picker that only offers unused ones. */
  private _entityList(
    l: string,
    list: string[],
    onChange: (list: string[]) => void,
    addLabel: TranslationKey,
    filter: (entity: { entity_id: string }) => boolean = this._freeClimate,
  ) {
    return html`
      ${
        list.length
          ? html`<div class="entity-list">
              ${list.map(
                (eid) =>
                  html`<div class="entity-row">
                    <ha-icon icon="mdi:radiator" aria-hidden="true"></ha-icon>
                    <span class="entity-name">${this._name(eid)}</span>
                    <rs-icon-button
                      size="sm"
                      icon="mdi:close"
                      .label=${localize("common.remove_named", l, { name: this._name(eid) })}
                      @click=${() => onChange(list.filter((e) => e !== eid))}
                    ></rs-icon-button>
                  </div>`,
              )}
            </div>`
          : nothing
      }
      <ha-entity-picker
        .hass=${this.hass}
        .value=${""}
        .includeDomains=${["climate"]}
        .entityFilter=${filter}
        .label=${localize(addLabel, l)}
        @value-changed=${(e: CustomEvent) => {
          const v = e.detail?.value as string;
          if (v && !list.includes(v)) onChange([...list, v]);
          (e.target as HTMLElement & { value: string }).value = "";
        }}
      ></ha-entity-picker>
    `;
  }

  private _name(entityId: string): string {
    return (this.hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
  }

  static styles = [
    RsSettingsBase.settingsBaseStyles,
    css`
      .radiator {
        padding: var(--rs-space-2) 0;
        border-bottom: 1px solid var(--divider-color);
      }
      .radiator ha-select {
        width: 100%;
      }
      .section-title {
        display: flex;
        align-items: center;
        gap: var(--rs-space-1);
      }
      .warn {
        margin: var(--rs-space-2) 0 0;
        font-size: 13px;
        color: var(--rs-err-text);
      }
      .status {
        margin-top: var(--rs-space-3);
        padding: var(--rs-space-3);
        border-radius: var(--rs-radius-sm);
        background: var(--rs-fill);
        font-size: 13px;
      }
      .status-head {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--rs-space-2);
        margin-bottom: var(--rs-space-2);
      }
      .tag {
        padding: 1px 8px;
        border-radius: 999px;
        background: var(--divider-color);
        font-size: 12px;
      }
      dl {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 2px var(--rs-space-3);
        margin: 0;
      }
      dt {
        color: var(--secondary-text-color);
      }
      dd {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .group-card {
        margin-bottom: var(--rs-space-3);
        padding: var(--rs-space-3);
        border: 1px solid var(--divider-color);
        border-radius: var(--rs-radius-sm);
        --rs-settings-inline: 0px;
      }
      .group-head {
        display: flex;
        align-items: center;
        gap: var(--rs-space-2);
      }
      .group-head ha-textfield {
        flex: 1;
      }
      .suggestions {
        margin-top: var(--rs-space-2);
      }
      .entity-list {
        display: flex;
        flex-direction: column;
        gap: 2px;
        margin-bottom: var(--rs-space-2);
      }
      .entity-row {
        display: flex;
        align-items: center;
        gap: var(--rs-space-3);
        padding: 2px 4px 2px 12px;
        border-radius: var(--rs-radius-sm);
        background: var(--rs-fill);
        --mdc-icon-size: 18px;
      }
      .entity-row ha-icon {
        color: var(--secondary-text-color);
      }
      .entity-name {
        flex: 1;
        min-width: 0;
        font-size: var(--rs-font-md);
        overflow-wrap: anywhere;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-settings-hybrid": RsSettingsHybrid;
  }
}
