cask "download-engine" do
  arch arm: "arm64", intel: "x64"

  version "3.23.0"
  sha256 arm:   "dd28ad375a348e8516a52bce33634d8f87a1ec9eb0425eaeb55f3184b27ad857",
         intel: "c3a2d3164aa53235cfe6b4c7ebbd375f65ddbfc45ca493855da1ba3aed073cee"

  url "https://github.com/JasXTD/Download-Engine/releases/download/v#{version}/DownloadEngine-#{version}-macos-#{arch}-preview.zip",
      verified: "github.com/JasXTD/Download-Engine/"
  name "Download Engine"
  desc "Download manager for files, videos and torrents"
  homepage "https://jasxtd.github.io/Download-Engine/"

  depends_on macos: ">= :big_sur"

  app "Download Engine.app"

  caveats <<~EOS
    This preview is ad-hoc signed and has not been notarized by Apple.
    macOS may prevent it from opening.
  EOS
end
