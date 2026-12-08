// Minimal ambient declarations for the Claude Code plugin runtime and its test harness.
// Claude Code provides these virtual modules inside its own binary (not published as an npm package),
// so CI and local_ci.py run `tsc --noEmit` against these declarations to catch type regressions in
// hooks/*.ts, hooks/register.tsx and tests/fleet-board.test.tsx.

type Shaped<T> = T

declare namespace JSX {
  interface Element {}
  interface IntrinsicElements {
    [elemName: string]: any
  }
}

declare function Box(props: Record<string, any>): JSX.Element
declare function Text(props: Record<string, any>): JSX.Element
declare function Button(props: {
  onPress?: (event: { surface?: string; [key: string]: any }) => any
  [key: string]: any
}): JSX.Element

declare module 'claude-code' {
  export interface PluginState {}

  export type Atom<T> = {
    readonly plugin: string
    readonly key: string
    readonly initial: T
  }

  export function atom<
    P extends keyof PluginState & string,
    K extends keyof PluginState[P] & string,
  >(
    key: { readonly plugin: P; readonly key: K },
    initial: PluginState[P][K],
    options?: { shape?: string },
  ): Atom<PluginState[P][K]>

  export function read<T>($: EngineInterface, ref: Atom<T>): Promise<T>
  export function update<T>($: EngineInterface, ref: Atom<T>, fn: (current: T) => T): Promise<T>

  export type Handler = ($: EngineInterface, event: any, next: (event?: any) => Promise<any>) => any
  export interface On {
    (event: string, handler: Handler): void
    (event: string, filter: Record<string, any>, handler: Handler): void
  }

  export interface EngineInterface {
    env: { get(name: string): Promise<string | undefined> }
    fs: {
      read(path: string): Promise<string>
      write(path: string, text: string, options?: { ifVersion?: any; [key: string]: any }): Promise<{ isSet?: boolean } | any>
      stat(path: string): Promise<{ version?: any; size?: number; mtimeMs?: number; [key: string]: any }>
      exists(path: string): Promise<boolean>
      list(path: string): Promise<{ name: string; kind: 'file' | 'dir' | 'other'; size: number; mtimeMs: number; isLink: boolean }[]>
      remove(path: string, options?: { ifVersion?: any }): Promise<{ isDeleted?: boolean } | any>
      mkdir(path: string): Promise<void>
    }
    process: {
      run(argv: string[], options?: { cwd?: string; timeoutMs?: number; env?: Record<string, string> }): Promise<{
        exitCode: number
        stdout: string
        stderr: string
        isStdoutTruncated?: boolean
        isStderrTruncated?: boolean
      }>
      kill(pid: number, signal?: string): Promise<void>
    }
    clock: {
      now(): Promise<number>
      every(ms: number, fn: () => void | Promise<void>): Promise<void>
    }
    session: {
      id(): Promise<string>
      surfaces(): Promise<string[]>
    }
    command: {
      register(options: Record<string, any>): Promise<any>
    }
    ui: {
      open(options: Record<string, any>): Promise<{ isPlaced?: boolean; reason?: string }>
      close(id: string): Promise<void>
      panes(): Promise<{ id: string; [key: string]: any }[]>
      copy(options: { text: string; surface?: string; [key: string]: any }): Promise<any>
      toast(message: string | Record<string, any>, options?: Record<string, any>): Promise<any>
      notify(message: string | Record<string, any>, options?: Record<string, any>): Promise<{ isSent?: boolean } | any>
      resolve(event: any): {
        Box: (props: Record<string, any>) => JSX.Element
        Text: (props: Record<string, any>) => JSX.Element
        Button: (props: {
          onPress?: (event: { surface?: string; [key: string]: any }) => any
          [key: string]: any
        }) => JSX.Element
      }
      registerComponent?(name: string, component: any): void
      [key: string]: any
    }
    prompt: {
      fill(options: string | { text: string; [key: string]: any }): Promise<{ isFilled?: boolean; text?: string; cursor?: number }>
    }
    config: {
      get(key: string): Promise<any>
    }
    state: Record<string, any>
    [key: string]: any
  }

  export type Register = (on: On, options?: any) => void
}

declare module 'claude-code/testing' {
  import type { On } from 'claude-code'

  export interface MountedUI {
    find(query: { type?: string; text?: string | RegExp; [key: string]: any }): Promise<any>
    findAll(query: { type?: string; text?: string | RegExp; [key: string]: any }): Promise<any[]>
    press(target: any): Promise<void>
    key(key: string): Promise<void>
    unmount(): Promise<void>
    [key: string]: any
  }

  export interface Engine {
    session: {
      start(options?: Record<string, any>): Promise<void>
      attach(options?: Record<string, any>): Promise<any>
      end?(options?: Record<string, any>): Promise<void>
      [key: string]: any
    }
    ui: {
      mount(options: Record<string, any>): Promise<MountedUI>
      [key: string]: any
    }
    command: {
      run(options: string | Record<string, any>, args?: string): Promise<{ text?: string; [key: string]: any }>
      [key: string]: any
    }
    clock: {
      tick(ms?: number): Promise<void>
      [key: string]: any
    }
    [key: string]: any
  }

  export interface TestFn {
    (name: string, fn: ($: Engine, on: On) => void | Promise<void>): void
    (name: string, options: Record<string, any>, fn: ($: Engine, on: On) => void | Promise<void>): void
  }
  export const test: TestFn

  export interface ExpectFn {
    (actual: any): any
    stringMatching(pattern: string | RegExp): any
    arrayContaining(items: any[]): any
    objectContaining(obj: Record<string, any>): any
    any(ctor: any): any
  }
  export const expect: ExpectFn
  export const mock: any
}
