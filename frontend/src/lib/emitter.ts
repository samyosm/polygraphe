type Listener = () => void;

/** Notifies subscribers; the base of the stores read with useSyncExternalStore. */
export class Emitter {
  private listeners = new Set<Listener>();

  /** Arrow function so it can be passed around unbound (e.g. to useSyncExternalStore). */
  subscribe = (listener: Listener) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  protected emit() {
    for (const listener of this.listeners) listener();
  }
}
