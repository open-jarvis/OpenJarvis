import CoreLocation
import Foundation
import MapKit

enum LocationTools {
    private static let toolNames: Set<String> = [
        "get_current_location",
        "search_nearby",
        "get_directions",
        "get_weather",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "get_current_location",
                description: "Get the user's current GPS coordinates, accuracy, and a human-readable address.",
                parameters: ToolSchema.object([:])
            ),
            OllamaTool(
                name: "search_nearby",
                description: "Search for places (businesses, POIs) near the user or near a named place.",
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("What to search for, e.g. \"coffee\", \"pharmacy\""),
                    "near": ToolSchema.string("Optional city or address to search around instead of the user's current location"),
                    "limit": ToolSchema.number("Maximum results (default 8)"),
                ], required: ["query"])
            ),
            OllamaTool(
                name: "get_directions",
                description: "Estimate travel time and distance from the user to a destination and provide an Apple Maps directions link.",
                parameters: ToolSchema.object([
                    "destination": ToolSchema.string("Address or place name to navigate to"),
                    "mode": ToolSchema.string("Travel mode", enum: ["driving", "walking", "transit"]),
                ], required: ["destination"])
            ),
            OllamaTool(
                name: "get_weather",
                description: "Current conditions and a 3-day forecast (°F, mph) for the user or a named place. Uses Open-Meteo.",
                parameters: ToolSchema.object([
                    "location": ToolSchema.string("Optional city or address; defaults to current location"),
                ])
            ),
        ]
    }

    static func handles(_ name: String) -> Bool {
        toolNames.contains(name)
    }

    static func execute(name: String, arguments: [String: JSONValue]) async -> ToolOutcome {
        switch name {
        case "get_current_location":
            return await getCurrentLocation()
        case "search_nearby":
            return await searchNearby(arguments)
        case "get_directions":
            return await getDirections(arguments)
        case "get_weather":
            return await getWeather(arguments)
        default:
            return ("Unknown location tool \"\(name)\".", "Unknown tool")
        }
    }

    // MARK: - Tools

    private static func getCurrentLocation() async -> ToolOutcome {
        do {
            let location = try await LocationService.shared.currentLocation()
            let address = await LocationService.shared.placeDescription(for: location) ?? ""
            let city = address.split(separator: ",").dropFirst().first.map { $0.trimmingCharacters(in: .whitespaces) } ?? ""

            let payload: [String: JSONValue] = [
                "latitude": .number(location.coordinate.latitude),
                "longitude": .number(location.coordinate.longitude),
                "accuracy_meters": .number(location.horizontalAccuracy),
                "address": .string(address),
                "city": .string(city),
            ]
            let result = encodeJSON(payload) ?? "latitude: \(location.coordinate.latitude), longitude: \(location.coordinate.longitude)"
            return (result, "Got current location")
        } catch {
            return (error.localizedDescription, "Location unavailable")
        }
    }

    private static func searchNearby(_ args: [String: JSONValue]) async -> ToolOutcome {
        guard let query = args["query"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !query.isEmpty else {
            return ("Error: query is required.", "Could not search nearby")
        }
        let limit = Int(args["limit"]?.doubleValue ?? 8)
        let cappedLimit = min(max(limit, 1), 25)
        let nearName = args["near"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines)

        do {
            let anchor = try await resolveAnchorLocation(near: nearName)
            let request = MKLocalSearch.Request()
            request.naturalLanguageQuery = query
            request.region = MKCoordinateRegion(
                center: anchor.coordinate,
                latitudinalMeters: 10_000,
                longitudinalMeters: 10_000
            )

            let response = try await MKLocalSearch(request: request).start()
            let sorted = response.mapItems
                .compactMap { item -> (MKMapItem, Double)? in
                    guard let itemLocation = item.placemark.location else { return nil }
                    let meters = anchor.distance(from: itemLocation)
                    return (item, meters)
                }
                .sorted { $0.1 < $1.1 }
                .prefix(cappedLimit)

            if sorted.isEmpty {
                return ("No places found for \"\(query)\".", "Searched nearby for “\(query)”")
            }

            let results: [JSONValue] = sorted.map { item, meters in
                let miles = meters / 1609.344
                let coord = item.placemark.coordinate
                let name = item.name ?? "Unknown"
                let address = Self.formattedAddress(placemark: item.placemark)
                let category = item.pointOfInterestCategory?.rawValue ?? ""
                let phone = item.phoneNumber ?? ""
                let website = item.url?.absoluteString ?? ""
                let link = appleMapsPlaceLink(name: name, latitude: coord.latitude, longitude: coord.longitude)

                return .object([
                    "name": .string(name),
                    "category": .string(category),
                    "address": .string(address),
                    "phone": .string(phone),
                    "website": .string(website),
                    "distance_miles": .number((miles * 10).rounded() / 10),
                    "maps_link": .string(link),
                ])
            }

            let payload: [String: JSONValue] = ["results": .array(results)]
            let activityNear = (nearName?.isEmpty == false) ? " near \(nearName!)" : ""
            return (encodeJSON(payload) ?? "Found \(results.count) places.", "Searched nearby for “\(query)”\(activityNear)")
        } catch {
            return (friendlyError(error), "Could not search nearby")
        }
    }

    private static func getDirections(_ args: [String: JSONValue]) async -> ToolOutcome {
        guard let destinationQuery = args["destination"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !destinationQuery.isEmpty else {
            return ("Error: destination is required.", "Could not get directions")
        }

        let modeRaw = args["mode"]?.stringValue?.lowercased() ?? "driving"
        let transport: MKDirectionsTransportType
        let dirflg: String
        switch modeRaw {
        case "walking":
            transport = .walking
            dirflg = "w"
        case "transit":
            transport = .transit
            dirflg = "r"
        default:
            transport = .automobile
            dirflg = "d"
        }

        do {
            let current = try await LocationService.shared.currentLocation()
            let destinationItem = try await resolveMapItem(query: destinationQuery)

            let request = MKDirections.Request()
            request.source = MKMapItem(placemark: MKPlacemark(coordinate: current.coordinate))
            request.destination = destinationItem
            request.transportType = transport

            let eta = try await MKDirections(request: request).calculateETA()
            let minutes = Int((eta.expectedTravelTime / 60.0).rounded())
            let miles = eta.distance / 1609.344
            let destCoord = destinationItem.placemark.coordinate
            let mapsLink = "https://maps.apple.com/?saddr=Current%20Location&daddr=\(destCoord.latitude),\(destCoord.longitude)&dirflg=\(dirflg)"

            let payload: [String: JSONValue] = [
                "destination": .string(destinationQuery),
                "mode": .string(modeRaw),
                "travel_time_minutes": .number(Double(minutes)),
                "distance_miles": .number((miles * 10).rounded() / 10),
                "maps_directions_link": .string(mapsLink),
            ]
            return (encodeJSON(payload) ?? "ETA \(minutes) min, \(String(format: "%.1f", miles)) mi.", "Directions to “\(destinationQuery)”")
        } catch {
            return (friendlyError(error), "Could not get directions")
        }
    }

    private static func getWeather(_ args: [String: JSONValue]) async -> ToolOutcome {
        let locationName = args["location"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines)

        do {
            let coordinate: CLLocationCoordinate2D
            var placeLabel: String

            if let locationName, !locationName.isEmpty {
                let item = try await resolveMapItem(query: locationName)
                coordinate = item.placemark.coordinate
                placeLabel = item.name ?? locationName
            } else {
                let current = try await LocationService.shared.currentLocation()
                coordinate = current.coordinate
                placeLabel = await LocationService.shared.placeDescription(for: current) ?? "Current location"
            }

            let forecast = try await fetchOpenMeteo(latitude: coordinate.latitude, longitude: coordinate.longitude)
            let payload = buildWeatherPayload(place: placeLabel, forecast: forecast)
            return (encodeJSON(payload) ?? "Weather loaded.", "Weather for “\(shortPlace(placeLabel))”")
        } catch {
            return (friendlyError(error), "Could not fetch weather")
        }
    }

    // MARK: - Geocoding

    private static func resolveAnchorLocation(near: String?) async throws -> CLLocation {
        if let near, !near.isEmpty {
            let item = try await resolveMapItem(query: near)
            guard let location = item.placemark.location else {
                throw LocationServiceError.locationUnavailable("Could not find “\(near)” on the map.")
            }
            return location
        }
        return try await LocationService.shared.currentLocation()
    }

    private static func resolveMapItem(query: String) async throws -> MKMapItem {
        let request = MKLocalSearch.Request()
        request.naturalLanguageQuery = query
        let response = try await MKLocalSearch(request: request).start()
        if let first = response.mapItems.first {
            return first
        }
        let geocoder = CLGeocoder()
        let placemarks = try await geocoder.geocodeAddressString(query)
        guard let placemark = placemarks.first else {
            throw LocationServiceError.locationUnavailable("Could not find “\(query)” on the map.")
        }
        return MKMapItem(placemark: MKPlacemark(placemark: placemark))
    }

    // MARK: - Open-Meteo

    private nonisolated struct OpenMeteoForecast: Decodable, Sendable {
        let current: Current
        let daily: Daily

        struct Current: Decodable, Sendable {
            let temperature_2m: Double
            let apparent_temperature: Double
            let relative_humidity_2m: Int
            let weather_code: Int
            let wind_speed_10m: Double
            let precipitation: Double
        }

        struct Daily: Decodable, Sendable {
            let time: [String]
            let weather_code: [Int]
            let temperature_2m_max: [Double]
            let temperature_2m_min: [Double]
            let precipitation_probability_max: [Int]
            let sunrise: [String]
            let sunset: [String]
        }
    }

    private static func fetchOpenMeteo(latitude: Double, longitude: Double) async throws -> OpenMeteoForecast {
        var components = URLComponents(string: "https://api.open-meteo.com/v1/forecast")!
        components.queryItems = [
            URLQueryItem(name: "latitude", value: String(latitude)),
            URLQueryItem(name: "longitude", value: String(longitude)),
            URLQueryItem(name: "current", value: "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,precipitation"),
            URLQueryItem(name: "daily", value: "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset"),
            URLQueryItem(name: "forecast_days", value: "3"),
            URLQueryItem(name: "temperature_unit", value: "fahrenheit"),
            URLQueryItem(name: "wind_speed_unit", value: "mph"),
            URLQueryItem(name: "timezone", value: "auto"),
        ]
        guard let url = components.url else {
            throw LocationServiceError.locationUnavailable("Invalid weather request.")
        }

        let (data, response) = try await URLSession.shared.data(from: url)
        guard let http = response as? HTTPURLResponse, (200 ..< 300).contains(http.statusCode) else {
            throw LocationServiceError.locationUnavailable("Weather service unavailable.")
        }
        return try JSONDecoder().decode(OpenMeteoForecast.self, from: data)
    }

    private static func buildWeatherPayload(place: String, forecast: OpenMeteoForecast) -> [String: JSONValue] {
        let current = forecast.current
        let currentBlock: [String: JSONValue] = [
            "conditions": .string(wmoDescription(current.weather_code)),
            "temperature_f": .number(current.temperature_2m),
            "feels_like_f": .number(current.apparent_temperature),
            "humidity_percent": .number(Double(current.relative_humidity_2m)),
            "wind_mph": .number(current.wind_speed_10m),
            "precipitation_in": .number(current.precipitation / 25.4),
        ]

        let dayCount = min(forecast.daily.time.count, 3)
        var days: [JSONValue] = []
        for index in 0 ..< dayCount {
            let day: [String: JSONValue] = [
                "date": .string(forecast.daily.time[index]),
                "conditions": .string(wmoDescription(forecast.daily.weather_code[index])),
                "high_f": .number(forecast.daily.temperature_2m_max[index]),
                "low_f": .number(forecast.daily.temperature_2m_min[index]),
                "precipitation_chance_percent": .number(Double(forecast.daily.precipitation_probability_max[index])),
                "sunrise": .string(forecast.daily.sunrise[index]),
                "sunset": .string(forecast.daily.sunset[index]),
            ]
            days.append(.object(day))
        }

        return [
            "place": .string(place),
            "current": .object(currentBlock),
            "forecast_3_day": .array(days),
        ]
    }

    // MARK: - Helpers

    private static func formattedAddress(placemark: MKPlacemark) -> String {
        if let title = placemark.title, !title.isEmpty { return title }
        let lines = [
            placemark.thoroughfare,
            placemark.locality,
            placemark.administrativeArea,
            placemark.postalCode,
        ].compactMap { $0 }
        return lines.joined(separator: ", ")
    }

    private static func appleMapsPlaceLink(name: String, latitude: Double, longitude: Double) -> String {
        let encodedName = name.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? name
        return "https://maps.apple.com/?q=\(encodedName)&ll=\(latitude),\(longitude)"
    }

    private static func wmoDescription(_ code: Int) -> String {
        switch code {
        case 0: return "Clear"
        case 1: return "Mainly clear"
        case 2: return "Partly cloudy"
        case 3: return "Overcast"
        case 45, 48: return "Fog"
        case 51, 53, 55: return "Drizzle"
        case 56, 57: return "Freezing drizzle"
        case 61, 63, 65: return "Rain"
        case 66, 67: return "Freezing rain"
        case 71, 73, 75: return "Snow"
        case 77: return "Snow grains"
        case 80, 81, 82: return "Rain showers"
        case 85, 86: return "Snow showers"
        case 95: return "Thunderstorm"
        case 96, 99: return "Thunderstorm with hail"
        default: return "Unknown (\(code))"
        }
    }

    private static func encodeJSON(_ object: [String: JSONValue]) -> String? {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(JSONValue.object(object)) else { return nil }
        let text = String(data: data, encoding: .utf8) ?? ""
        if text.count > 4000 {
            return String(text.prefix(3997)) + "..."
        }
        return text
    }

    private static func friendlyError(_ error: Error) -> String {
        if let localized = error as? LocalizedError, let description = localized.errorDescription {
            return description
        }
        return "Error: \(error.localizedDescription)"
    }

    private static func shortPlace(_ place: String) -> String {
        if place.count <= 40 { return place }
        return String(place.prefix(37)) + "..."
    }
}