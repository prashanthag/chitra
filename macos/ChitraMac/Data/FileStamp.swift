import Foundation

/// Identifies one state of a file. Any write, rename or replacement changes it,
/// even when the size and modification date are kept (ctime cannot be set back).
struct FileStamp: Hashable {
    let device: Int32
    let inode: UInt64
    let size: Int64
    let modified: Double
    let changed: Double

    init?(path: String) {
        var st = stat()
        guard lstat(path, &st) == 0 else { return nil }
        device = st.st_dev
        inode = st.st_ino
        size = Int64(st.st_size)
        modified = Double(st.st_mtimespec.tv_sec) + Double(st.st_mtimespec.tv_nsec) / 1e9
        changed = Double(st.st_ctimespec.tv_sec) + Double(st.st_ctimespec.tv_nsec) / 1e9
    }
}
