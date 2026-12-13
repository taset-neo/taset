// Compute English sentence embeddings using only the installed Apple model.
import Foundation
import NaturalLanguage

struct Output: Encodable {
    let revision: Int
    let vectors: [[Double]?]
}
do {
    let input = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
    guard input.count <= 128, input.allSatisfy({ $0.utf8.count <= 64000 }) else {
        throw NSError(domain: "Input batch exceeds the supported size", code: 1)
    }
    guard let model = NLEmbedding.sentenceEmbedding(for: .english) else {
        throw NSError(domain: "English on-device sentence model unavailable", code: 2)
    }
    let output = Output(revision: model.revision, vectors: input.map { model.vector(for: $0) })
    FileHandle.standardOutput.write(try JSONEncoder().encode(output))
} catch {
    FileHandle.standardError.write(Data("Embedding failed: \(error.localizedDescription)\n".utf8))
    exit(1)
}
