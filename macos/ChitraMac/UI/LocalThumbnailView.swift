import AppKit
import Photos
import QuickLookThumbnailing
import SwiftUI

/// Small previews of files and Photos items on this Mac.
enum LocalThumbnails {
    static let side: CGFloat = 44
    private static let cache: NSCache<NSString, NSImage> = {
        let c = NSCache<NSString, NSImage>()
        c.countLimit = 1000
        return c
    }()

    static func image(for record: BackedUpRecord) async -> NSImage? {
        // The size is in the key so a replaced file gets a new preview.
        let key = "\(record.sourceKey)|\(record.size)" as NSString
        if let hit = cache.object(forKey: key) { return hit }
        let image: NSImage?
        if let path = record.localFilePath {
            image = await fileThumbnail(URL(fileURLWithPath: path))
        } else if let id = record.photosLocalIdentifier {
            image = await photosThumbnail(id)
        } else {
            image = nil
        }
        if let image { cache.setObject(image, forKey: key) }
        return image
    }

    private static func fileThumbnail(_ url: URL) async -> NSImage? {
        let request = QLThumbnailGenerator.Request(
            fileAt: url, size: CGSize(width: side, height: side), scale: 2, representationTypes: .thumbnail)
        return try? await QLThumbnailGenerator.shared.generateBestRepresentation(for: request).nsImage
    }

    private static func photosThumbnail(_ id: String) async -> NSImage? {
        guard MacMediaSources.hasPhotosAccess(),
              let asset = PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil).firstObject
        else { return nil }
        let opts = PHImageRequestOptions()
        opts.deliveryMode = .fastFormat // calls back exactly once
        opts.resizeMode = .fast
        opts.isNetworkAccessAllowed = false // never download from iCloud for a preview
        return await withCheckedContinuation { cont in
            PHImageManager.default().requestImage(
                for: asset, targetSize: CGSize(width: side * 2, height: side * 2),
                contentMode: .aspectFill, options: opts
            ) { image, _ in cont.resume(returning: image) }
        }
    }
}

struct LocalThumbnailView: View {
    let record: BackedUpRecord
    @State private var image: NSImage?

    private var isVideo: Bool { record.mediaKind == "video" }

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .scaledToFill()
                    .frame(width: LocalThumbnails.side, height: LocalThumbnails.side)
                if isVideo {
                    Image(systemName: "video.fill")
                        .font(.system(size: 9))
                        .foregroundStyle(.white)
                        .padding(3)
                        .background(.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 3))
                        .padding(2)
                }
            } else {
                Image(systemName: isVideo ? "video.fill" : "photo.fill")
                    .foregroundStyle(isVideo ? .purple : .blue)
                    .frame(width: LocalThumbnails.side, height: LocalThumbnails.side)
                    .background(Color.secondary.opacity(0.1))
            }
        }
        .frame(width: LocalThumbnails.side, height: LocalThumbnails.side)
        .clipShape(RoundedRectangle(cornerRadius: 5))
        .accessibilityHidden(true) // the row names the file
        .task(id: record) { image = await LocalThumbnails.image(for: record) }
    }
}
