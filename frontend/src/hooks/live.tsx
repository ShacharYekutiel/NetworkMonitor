import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { LiveSocket, type WsState } from '../api/ws';
import type { WsMessage } from '../api/types';
import {
  applyLiveMessage,
  cancelArpRefetch,
  cancelViewRefetch,
  InvalidationBatcher,
} from '../lib/liveCache';
import { refetchLive, Resyncer } from '../lib/liveResync';
import { useAuth } from './auth';

const Ctx = createContext<WsState>('closed');
const SocketCtx = createContext<LiveSocket | null>(null);
const ResyncCtx = createContext(false);
/** Tests: provide a socket and a connection state without a real WebSocket. */
export { Ctx as WsStateContext, SocketCtx as LiveSocketContext, ResyncCtx as LiveResyncContext };

export function LiveProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const { state: authState, expire, setupRequired } = useAuth();
  const [wsState, setWsState] = useState<WsState>('closed');
  const [catchingUp, setCatchingUp] = useState(false);
  const resyncer = useRef<Resyncer | null>(null);

  const socket = useMemo(
    () =>
      new LiveSocket({
        onUnauthorized: () => expire(),
        onSetupRequired: () => setupRequired(),
        // Frames sent while disconnected are not replayed: refetch every live query on screen
        // (events, incidents, logs, ... included; lib/liveResync lists the few that are not).
        onReconnect: () => void refetchLive(qc),
        // [ws-burst] the server dropped frames for this socket: the same refetch, shown as
        // "Catching up…" next to the connection state until it is done.
        onResync: () => resyncer.current?.request(),
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [qc],
  );

  useEffect(() => {
    if (authState !== 'authenticated') return;
    const batch = new InvalidationBatcher(qc);
    const offMsg = socket.subscribe((m) => applyLiveMessage(qc, m, batch));
    const offState = socket.onState(setWsState);
    const rs = new Resyncer(qc, setCatchingUp);
    resyncer.current = rs;
    socket.start();
    return () => {
      rs.dispose();
      resyncer.current = null;
      setCatchingUp(false);
      offMsg();
      offState();
      socket.stop();
      batch.dispose();
      cancelArpRefetch(qc);
      cancelViewRefetch(qc);
    };
  }, [authState, socket, qc]);

  return (
    <SocketCtx.Provider value={socket}>
      <Ctx.Provider value={wsState}>
        <ResyncCtx.Provider value={catchingUp}>{children}</ResyncCtx.Provider>
      </Ctx.Provider>
    </SocketCtx.Provider>
  );
}

/**
 * [2b-3] Receives every WS message of the given types while mounted; when `topic` is set the
 * server topic is subscribed for that time (reference-counted, re-sent after reconnects).
 */
export function useLiveMessages(
  types: WsMessage['type'][],
  handler: (msg: WsMessage) => void,
  topic?: string | null,
): void {
  const socket = useContext(SocketCtx);
  const ref = useRef(handler);
  ref.current = handler;
  const key = types.join(',');
  useEffect(() => {
    if (!socket) return;
    const wanted = new Set(key.split(','));
    const off = socket.subscribe((m) => {
      if (wanted.has(m.type)) ref.current(m);
    });
    const release = topic ? socket.subscribeTopic(topic) : null;
    return () => {
      off();
      release?.();
    };
  }, [socket, key, topic]);
}

export function useLiveState(): WsState {
  return useContext(Ctx);
}

/** [ws-burst] True while the client refetches after a `resync` frame. */
export function useLiveCatchingUp(): boolean {
  return useContext(ResyncCtx);
}
