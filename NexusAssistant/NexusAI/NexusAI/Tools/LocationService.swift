import CoreLocation
import Foundation

enum LocationServiceError: LocalizedError {
    case denied
    case restricted
    case timeout
    case locationUnavailable(String)

    var errorDescription: String? {
        switch self {
        case .denied:
            return "Location access is denied. Open Settings → Privacy & Security → Location Services, enable Location Services, then set Nexus to “While Using the App”."
        case .restricted:
            return "Location access is restricted on this device. Open Settings → Privacy & Security → Location Services and allow Nexus to use your location."
        case .timeout:
            return "Could not determine your location in time. Check that Location Services are on for Nexus in Settings, then try again."
        case let .locationUnavailable(message):
            return message
        }
    }
}

@MainActor
final class LocationService: NSObject, CLLocationManagerDelegate {
    static let shared = LocationService()

    private let manager = CLLocationManager()
    private var cachedLocation: CLLocation?
    private var cachedAt: Date?
    private var locationContinuation: CheckedContinuation<CLLocation, Error>?
    private var authContinuation: CheckedContinuation<Void, Error>?
    private var isRequestingLocation = false

    private override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
    }

    func currentLocation() async throws -> CLLocation {
        if let cachedLocation, let cachedAt, Date().timeIntervalSince(cachedAt) < 120 {
            return cachedLocation
        }

        try await ensureAuthorization()

        return try await withThrowingTaskGroup(of: CLLocation.self) { group in
            group.addTask { @MainActor in
                try await self.requestFreshLocation()
            }
            group.addTask { @MainActor in
                try await Task.sleep(for: .seconds(15))
                self.cancelPendingLocationRequest(with: .timeout)
                throw LocationServiceError.timeout
            }
            defer { group.cancelAll() }
            guard let location = try await group.next() else {
                throw LocationServiceError.timeout
            }
            return location
        }
    }

    private func cancelPendingLocationRequest(with error: LocationServiceError) {
        if let continuation = locationContinuation {
            locationContinuation = nil
            isRequestingLocation = false
            continuation.resume(throwing: error)
        }
    }

    func placeDescription(for location: CLLocation) async -> String? {
        let geocoder = CLGeocoder()
        do {
            let placemarks = try await geocoder.reverseGeocodeLocation(location)
            guard let placemark = placemarks.first else { return nil }
            return Self.formattedAddress(from: placemark)
        } catch {
            return nil
        }
    }

    private func ensureAuthorization() async throws {
        let status = manager.authorizationStatus
        switch status {
        case .authorizedAlways, .authorizedWhenInUse:
            return
        case .notDetermined:
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                authContinuation = continuation
                manager.requestWhenInUseAuthorization()
            }
        case .denied:
            throw LocationServiceError.denied
        case .restricted:
            throw LocationServiceError.restricted
        @unknown default:
            throw LocationServiceError.denied
        }
    }

    private func requestFreshLocation() async throws -> CLLocation {
        if isRequestingLocation {
            throw LocationServiceError.locationUnavailable("A location request is already in progress.")
        }
        isRequestingLocation = true
        defer { isRequestingLocation = false }

        return try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<CLLocation, Error>) in
            locationContinuation = continuation
            manager.requestLocation()
        }
    }

    private func finishLocation(with result: Result<CLLocation, Error>) {
        guard let continuation = locationContinuation else { return }
        locationContinuation = nil
        isRequestingLocation = false

        switch result {
        case let .success(location):
            cachedLocation = location
            cachedAt = Date()
            continuation.resume(returning: location)
        case let .failure(error):
            if let clError = error as? CLError, clError.code == .denied {
                continuation.resume(throwing: LocationServiceError.denied)
            } else if let clError = error as? CLError, clError.code == .locationUnknown {
                continuation.resume(throwing: LocationServiceError.locationUnavailable("Could not determine your location. Try again near a window or outdoors."))
            } else {
                continuation.resume(throwing: error)
            }
        }
    }

    private func resolveAuthorizationChange() {
        guard authContinuation != nil else { return }
        switch manager.authorizationStatus {
        case .authorizedAlways, .authorizedWhenInUse:
            authContinuation?.resume()
            authContinuation = nil
        case .denied:
            authContinuation?.resume(throwing: LocationServiceError.denied)
            authContinuation = nil
        case .restricted:
            authContinuation?.resume(throwing: LocationServiceError.restricted)
            authContinuation = nil
        case .notDetermined:
            break
        @unknown default:
            authContinuation?.resume(throwing: LocationServiceError.denied)
            authContinuation = nil
        }
    }

    private static func formattedAddress(from placemark: CLPlacemark) -> String {
        var streetParts: [String] = []
        if let number = placemark.subThoroughfare { streetParts.append(number) }
        if let street = placemark.thoroughfare { streetParts.append(street) }
        let streetLine = streetParts.joined(separator: " ")

        let components = [
            streetLine.isEmpty ? nil : streetLine,
            placemark.locality,
            placemark.administrativeArea,
            placemark.postalCode,
            placemark.country,
        ].compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }

        return components.joined(separator: ", ")
    }

    // MARK: - CLLocationManagerDelegate

    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor in
            self.resolveAuthorizationChange()
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        Task { @MainActor in
            guard let location = locations.last else { return }
            self.finishLocation(with: .success(location))
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        Task { @MainActor in
            self.finishLocation(with: .failure(error))
        }
    }
}