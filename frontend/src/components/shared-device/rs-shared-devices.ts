import { LitElement, html, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { DeviceConfig, HomeAssistant, RoomConfig, SharedDevice } from "../../types";
import { errorText } from "../../utils/errors";
import { fireSaveStatus } from "../../utils/events";
import { localize } from "../../utils/localize";
import { roomNameOf } from "../../utils/schedule-usage";
import {
  deviceChanges,
  deviceForOtherRoom,
  otherRoomsOf,
  patchSharedDevice,
  sensorForRoom,
  shortList,
} from "../../utils/shared-device";
import { showToast } from "../../utils/toast";
import type { CoilDryGlobal } from "../rs-device-settings";
import type { NewSharedDevice } from "./rs-shared-device-create";
import "./rs-shared-device-create";
import "./rs-shared-device-editor";

/** One room of `roommind/devices/rooms`; the answer's `removed` has the same form. */
interface DeviceRoom {
  area_id: string;
  device: DeviceConfig | null;
  temperature_sensor?: string;
  valve_protection_exclude?: boolean;
}

type View =
  | { kind: "edit"; entityId: string; room: string }
  | { kind: "create"; entityId: string; room: string };

/** Everything stored for a room, without what it does right now. */
const sameConfig = (a: RoomConfig, b?: RoomConfig) =>
  JSON.stringify({ ...a, live: undefined }) === JSON.stringify({ ...b, live: undefined });

/**
 * The dialogs for devices that serve several rooms (#276), one instance in the panel, so the
 * settings, a room and the dashboard open the same editor. Saves what they ask for, shows it at
 * once and takes the stored rooms again when the last save is through.
 */
@customElement("rs-shared-devices")
export class RsSharedDevices extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @property({ attribute: false }) public rooms: Record<string, RoomConfig> = {};
  @property({ attribute: false }) public sharedDevices: SharedDevice[] = [];
  @property({ type: Boolean }) public climateControlActive = true;
  @property({ type: Boolean }) public valveProtectionEnabled = false;
  @property({ attribute: false }) public coilDry!: CoilDryGlobal;
  /** Loads the rooms again after a save. */
  @property({ attribute: false }) public refresh: () => Promise<void> = async () => {};

  @state() private _view: View | null = null;
  @state() private _error = "";
  @state() private _creating = false;
  /** The rooms as they will be once the running saves are through. */
  @state() private _draft: Record<string, RoomConfig> | null = null;

  private _queue: Promise<void> = Promise.resolve();
  private _open = 0;

  edit(entityId: string, areaId = "") {
    this._error = "";
    this._view = { kind: "edit", entityId, room: areaId };
  }

  create(entityId = "", areaId = "") {
    this._error = "";
    this._view = { kind: "create", entityId, room: areaId };
  }

  /** Gives a device that other rooms have to one more room, asked for from that room. */
  async join(entityId: string, areaId: string) {
    const l = this.hass.language;
    if (!(await this._addRooms(entityId, [areaId])))
      this._toast(this._error || localize("room.error_save_fallback", l));
  }

  /** The stored rooms are up to date again once this is through. */
  async settled(): Promise<void> {
    while (this._open) await this._queue;
  }

  protected createRenderRoot() {
    return this;
  }

  render() {
    const view = this._view;
    if (!view) return nothing;
    const rooms = this._rooms();
    if (view.kind === "create")
      return html`<rs-shared-device-create
        .hass=${this.hass}
        .rooms=${rooms}
        .entityId=${view.entityId}
        .areaId=${view.room}
        .busy=${this._creating}
        .error=${this._error}
        @create=${this._onCreate}
        @closed=${this._close}
      ></rs-shared-device-create>`;
    const { entityId } = view;
    const served = this._served(entityId);
    // The last rooms went in another tab
    if (!served.length) return nothing;
    return html`<rs-shared-device-editor
      .hass=${this.hass}
      .entityId=${entityId}
      .served=${served}
      .rooms=${rooms}
      .sharedDevices=${this.sharedDevices}
      .climateControlActive=${this.climateControlActive}
      .valveProtectionEnabled=${this.valveProtectionEnabled}
      .coilDry=${this.coilDry}
      .focusRoom=${view.room}
      .error=${this._error}
      @device-patch=${(e: CustomEvent<{ areaId: string; changes: Partial<DeviceConfig> }>) =>
        this._onPatch(entityId, e.detail)}
      @valve-protection-exclude=${(e: CustomEvent<{ excluded: boolean }>) =>
        this._onExclude(entityId, e.detail.excluded)}
      @rooms-add=${(e: CustomEvent<{ areaIds: string[] }>) =>
        void this._addRooms(entityId, e.detail.areaIds)}
      @rooms-remove=${(e: CustomEvent<{ areaIds: string[] }>) =>
        void this._onRemove(entityId, e.detail.areaIds)}
      @control-on=${(e: CustomEvent<{ areaId: string }>) => this._onControlOn(e.detail.areaId)}
      @open-room=${(e: CustomEvent<{ areaId: string }>) => {
        this._close();
        this.dispatchEvent(
          new CustomEvent("area-selected", { detail: e.detail, bubbles: true, composed: true }),
        );
      }}
      @closed=${this._close}
    ></rs-shared-device-editor>`;
  }

  private _close = () => {
    this._view = null;
    this._error = "";
  };

  private _rooms(): Record<string, RoomConfig> {
    return this._draft ?? this.rooms;
  }

  private _nameOf() {
    return roomNameOf(this._rooms(), this.hass.areas);
  }

  private _served(entityId: string): string[] {
    return otherRoomsOf(entityId, this._rooms(), "", this._nameOf());
  }

  private _device(entityId: string): string {
    return (this.hass.states[entityId]?.attributes?.friendly_name as string) || entityId;
  }

  private _entry(entityId: string, areaId = this._served(entityId)[0]): DeviceConfig | undefined {
    return this._rooms()[areaId]?.devices?.find((d) => d.entity_id === entityId);
  }

  // ---- What the dialogs ask for ----

  private _onCreate = async (e: CustomEvent<NewSharedDevice>) => {
    const { device, rooms } = e.detail;
    const id = device.entity_id;
    const before = this._rooms();
    this._creating = true;
    try {
      const done = await this._save(
        id,
        rooms.map((r) => ({ ...r, device })),
      );
      if (!done) return;
    } finally {
      this._creating = false;
    }
    // Closed meanwhile: the device is set up, the editor stays closed
    if (this._view?.kind === "create") this.edit(id);
    const count = this._served(id).length;
    this._toast(
      localize("shared.created", this.hass.language, { device: this._device(id), count }),
      this._undoAdding(
        id,
        rooms.map((r) => r.area_id),
        before,
      ),
    );
  };

  /** What the undo of adding rooms needs: how they were before, and how adding left them. */
  private _undoAdding(entityId: string, areaIds: string[], before: typeof this.rooms) {
    const after = this.rooms;
    return () => this._takeBack(entityId, areaIds, before, after);
  }

  /**
   * Undo of adding rooms: device and sensor go, a room set up by it is gone again. Only what is
   * still as adding left it: a room set up further meanwhile stays.
   */
  private async _takeBack(
    entityId: string,
    areaIds: string[],
    before: typeof this.rooms,
    after: typeof this.rooms,
  ) {
    await this.refresh();
    const now = this.rooms;
    const has = (rooms: typeof this.rooms, id: string) =>
      !!rooms[id]?.devices?.some((d) => d.entity_id === entityId);
    const added = areaIds.filter((id) => !has(before, id) && has(now, id));
    if (added.length) {
      const devices = added.map((area_id) => ({ area_id, device: null }));
      if (!(await this._save(entityId, devices))) return this._showFailure();
    }
    for (const area_id of areaIds) {
      if (!now[area_id]) continue;
      const sensor = now[area_id].temperature_sensor;
      if (!before[area_id]) {
        if (!sameConfig(now[area_id], after[area_id])) continue;
        const left = Object.fromEntries(
          Object.entries(this._rooms()).filter(([id]) => id !== area_id),
        );
        await this._run({ type: "roommind/rooms/delete", area_id }, left);
      } else if (
        sensor &&
        !before[area_id].temperature_sensor &&
        sensor === after[area_id]?.temperature_sensor
      ) {
        const change = { temperature_sensor: "" };
        await this._run(
          { type: "roommind/rooms/save", area_id, ...change },
          { ...this._rooms(), [area_id]: { ...this._rooms()[area_id], ...change } },
        );
      }
      if (this._error) return this._showFailure();
    }
  }

  /** An open dialog shows the reason itself. */
  private _showFailure() {
    if (!this._view) this._toast(this._error);
  }

  private async _addRooms(entityId: string, areaIds: string[]): Promise<boolean> {
    const device = this._entry(entityId);
    if (!device) return false;
    const before = this._rooms();
    const names = areaIds.map(this._nameOf());
    const done = await this._save(
      entityId,
      areaIds.map((area_id) => ({
        area_id,
        device: deviceForOtherRoom(device),
        temperature_sensor: sensorForRoom(area_id, before, this.hass),
      })),
    );
    if (!done) return false;
    this._toast(
      localize("shared.joined", this.hass.language, {
        room: shortList(names),
        device: this._device(entityId),
      }),
      this._undoAdding(entityId, areaIds, before),
    );
    return true;
  }

  private async _onRemove(entityId: string, areaIds: string[]) {
    const l = this.hass.language;
    const names = areaIds.map(this._nameOf());
    const left = this._served(entityId).filter((id) => !areaIds.includes(id));
    // One room left: from here on it is that room's own device, set up there
    if (left.length < 2 && this._view?.kind === "edit") this._close();
    const removed = await this._save(
      entityId,
      areaIds.map((area_id) => ({ area_id, device: null })),
    );
    if (!removed) return this._showFailure();
    const device = this._device(entityId);
    this._toast(
      left.length === 1
        ? localize("shared.last_room", l, { device, room: this._nameOf()(left[0]) })
        : left.length
          ? localize("shared.removed", l, { device, room: shortList(names) })
          : localize("shared.removed_all", l, { device }),
      async () => (await this._save(entityId, removed)) ?? this._showFailure(),
    );
  }

  private _onPatch(
    entityId: string,
    { areaId, changes }: { areaId: string; changes: Partial<DeviceConfig> },
  ) {
    const before = this._entry(entityId, areaId);
    if (!before) return;
    const changed = deviceChanges(before, changes);
    if (!Object.keys(changed).length) return;
    // Valve protection is for thermostats only
    const drop = changed.type === "ac" && this._excluded(entityId);
    void this._run(
      {
        type: "roommind/devices/update",
        entity_id: entityId,
        area_id: areaId,
        changes: changed,
        ...(drop ? { valve_protection_exclude: false } : {}),
      },
      patchSharedDevice(this._rooms(), entityId, areaId, changed, drop ? false : undefined),
    );
  }

  private _excluded(entityId: string): boolean {
    return Object.values(this._rooms()).some((r) => r.valve_protection_exclude?.includes(entityId));
  }

  private _onExclude(entityId: string, excluded: boolean) {
    const areaId = this._served(entityId)[0];
    void this._run(
      {
        type: "roommind/devices/update",
        entity_id: entityId,
        area_id: areaId,
        valve_protection_exclude: excluded,
      },
      patchSharedDevice(this._rooms(), entityId, areaId, {}, excluded),
    );
  }

  private _onControlOn(areaId: string) {
    const change = { climate_control_enabled: true };
    void this._run(
      { type: "roommind/rooms/save", area_id: areaId, ...change },
      { ...this._rooms(), [areaId]: { ...this._rooms()[areaId], ...change } },
    );
  }

  // ---- Saving ----

  /** Puts the device into rooms or takes it out; what was taken out, null = failed. */
  private async _save(entityId: string, changes: DeviceRoom[]): Promise<DeviceRoom[] | null> {
    const draft = { ...this._rooms() };
    for (const { area_id, device, temperature_sensor } of changes) {
      const room = draft[area_id] ?? ({ area_id, devices: [] } as unknown as RoomConfig);
      const devices = (room.devices ?? []).filter((d) => d.entity_id !== entityId);
      draft[area_id] = {
        ...room,
        devices: device ? [...devices, device] : devices,
        temperature_sensor: room.temperature_sensor || temperature_sensor || "",
      };
    }
    const result = await this._run<{ removed: DeviceRoom[] }>(
      { type: "roommind/devices/rooms", entity_id: entityId, rooms: changes },
      draft,
    );
    return result && result.removed;
  }

  /** One save after the other; the rooms are shown as `draft` until the last one is through. */
  private _run<T>(message: { type: string } & Record<string, unknown>, draft: typeof this.rooms) {
    this._draft = draft;
    this._error = "";
    this._open++;
    fireSaveStatus(this, "saving");
    const result = this._queue.then(async (): Promise<T | null> => {
      let answer: T | null = null;
      try {
        answer = await this.hass.callWS<T>(message);
        fireSaveStatus(this, "saved");
      } catch (err: unknown) {
        const l = this.hass.language;
        this._error = errorText(err, localize("room.error_save_fallback", l), l);
        fireSaveStatus(this, "error");
      }
      await this.refresh();
      if (--this._open === 0) this._draft = null;
      return answer;
    });
    this._queue = result.then(() => undefined);
    return result;
  }

  /** The toast outlives this element: without it the message would reach nobody. */
  private _toast(message: string, undo?: () => unknown) {
    const from = this.isConnected
      ? this
      : (document.querySelector<HTMLElement>("home-assistant") ?? this);
    showToast(from, message, this.hass.language, undo && (() => void undo()));
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "rs-shared-devices": RsSharedDevices;
  }
}
