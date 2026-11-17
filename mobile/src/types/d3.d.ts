// d3-scale 4.0.3、d3-shape 3.2.1 里用到的那几个函数的类型（设计第二轮批次 2.1，规格 5.7）。
// 没有装 @types/d3-scale、@types/d3-shape（不在批准下载的范围里），这里只声明实际用到的部分：
// scaleLinear 的 domain、range、nice、ticks 和取值；line 的 x、y、defined 和生成路径。

declare module 'd3-scale' {
  export interface ScaleLinear {
    (value: number): number
    domain(): [number, number]
    domain(d: [number, number]): ScaleLinear
    range(): [number, number]
    range(r: [number, number]): ScaleLinear
    nice(count?: number): ScaleLinear
    ticks(count?: number): number[]
  }
  export function scaleLinear(): ScaleLinear
}

declare module 'd3-shape' {
  export interface Line<T> {
    (data: T[]): string | null
    x(fn: (d: T, i: number) => number): Line<T>
    y(fn: (d: T, i: number) => number): Line<T>
    defined(fn: (d: T, i: number) => boolean): Line<T>
  }
  export function line<T>(): Line<T>
}
