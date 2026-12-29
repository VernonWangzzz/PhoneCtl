// 设备端纯 Kotlin 找色（RPC vision.findColor）：命中返回 {x,y,nx,ny,color,took_ms}，否则 null
var hit = findColor(params.color || "#F1F0F7", params.tolerance === undefined ? 8 : params.tolerance,
                    params.roi || null);
console.log("findColor => " + JSON.stringify(hit));
hit;
