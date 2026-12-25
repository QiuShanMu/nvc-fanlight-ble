import Foundation
import CoreBluetooth

let duration = Double(CommandLine.arguments.dropFirst().first.flatMap { Double($0) } ?? 8)
let start = Date()
func ts() -> String { String(format: "+%5.1fs", Date().timeIntervalSince(start)) }
func hex(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }
var hits = 0

final class D: NSObject, CBCentralManagerDelegate {
    var c: CBCentralManager!
    func centralManagerDidUpdateState(_ c: CBCentralManager) {
        if c.state == .poweredOn {
            c.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
        }
    }
    func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral, advertisementData ad: [String: Any], rssi R: NSNumber) {
        let sd = ad[CBAdvertisementDataServiceDataKey] as? [CBUUID: Data] ?? [:]
        for (k, v) in sd {
            let u = k.uuidString.uppercased()
            if u == "1400" || u == "00001400-0000-1000-8000-00805F9B34FB" {
                hits += 1
                print("\(ts()) id=\(p.identifier.uuidString.prefix(8)) rssi=\(R.intValue) svcData=1400:\(hex(v))")
                fflush(stdout)
            }
        }
    }
}
let d = D()
d.c = CBCentralManager(delegate: d, queue: nil)
DispatchQueue.main.asyncAfter(deadline: .now() + duration) {
    print("SCAN1400_DONE hits=\(hits)")
    exit(hits > 0 ? 0 : 1)
}
RunLoop.main.run()
