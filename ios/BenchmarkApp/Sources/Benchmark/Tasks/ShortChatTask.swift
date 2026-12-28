import Foundation

public struct ShortChatTask: BenchmarkTask {
    public let id = "short-chat"
    public let title = "Short chat"
    public let summary = "128-token assistant response. Measures TTFT and steady-state decode."

    public let prompt = "Explain what on-device AI means in simple terms."

    public let parameters = GenerationParameters(maxTokens: 128, temperature: 0.0, topP: 1.0)

    public init() {}
}

/// Four questions for runs with and without a helper model, each answered with up to 256 tokens.
/// The prompts have the same UTF-8 bytes as in `scripts/gen_task_prompts.py` and stay fixed under their ids.
public struct TextKindTask: BenchmarkTask {
    public let id: String
    public let title: String
    public let summary: String
    public let prompt: String
    public let parameters = GenerationParameters(maxTokens: 256, temperature: 0.0, topP: 1.0)

    public static let all: [TextKindTask] = [
        TextKindTask(
            id: "short-chat-japanese-gen256",
            title: "An explanation in Japanese",
            summary: "Up to 256 tokens of an explanation in Japanese. For rows with and without a helper model.",
            prompt: """
            オンデバイスAI、つまりスマートフォンやパソコンの中で直接動くAIとは何かを、やさしい言葉で説明してください。4つの段落で書いてください。1つ目の段落ではそれがどのようなものか、2つ目ではクラウドのAIとどう違うか、3つ目では毎日の暮らしの中での例を3つ、4つ目では苦手なことや限界を書いてください。どの段落も5文以上にして、箇条書きは使わず、ふつうの文章で書いてください。
            """),
        TextKindTask(
            id: "short-chat-from-text-gen256",
            title: "Fourteen questions about a given text",
            summary: "Up to 256 tokens of answers out of a given text. For rows with and without a helper model.",
            prompt: """
            These are the notes for visitors of the Harbor Museum.

            The museum stands on Pier 4. Tram 6 and bus 22 stop at Harbor Square, five minutes away on foot. It is open from Tuesday to Sunday between 10:00 and 18:00, and on Fridays until 21:00. The last entry is 45 minutes before closing time. It is closed on Mondays and on January 1.

            A ticket costs 14 euros for adults and 9 euros for students and for visitors over 65. Children under 12 enter free with an adult. After 18:00 on Fridays adults, students and visitors over 65 all pay 7 euros.

            The ship hall on the ground floor shows a fishing boat from 1908. Visitors may go on board in groups of up to eight. The first floor tells how the harbor was built between 1871 and 1893, with a model of the old cranes that moves every hour on the hour. The second floor has the map room and the cafe, which serves lunch from 11:30 to 14:30.

            Guided tours in English start at 11:00 and 15:00, last 50 minutes, cost 4 euros on top of the ticket, and meet at the anchor in the entrance hall. The lift reaches every floor, but not the lighthouse, which has 96 steps. Lockers take a coin of 1 euro and give it back. Photos are allowed without flash.

            Two adults, a student and a child of 10 want to visit on a Friday. Answer each question from the notes, in one full sentence each, and number the answers.
            1. How do they get there without a car, and how far is the walk?
            2. Until when is the museum open on that day, and when is the last entry?
            3. What do the tickets cost for all four in the morning?
            4. What do they cost for all four after 18:00?
            5. When do the guided tours in English start, how long do they take, and where do they meet?
            6. What does a tour add to the price of a ticket?
            7. What can they see on the ground floor, and how many people may go on board at once?
            8. When does the model of the cranes move, and on which floor is it?
            9. When and where can they have lunch?
            10. Which part of the museum cannot be reached by lift, and how many steps does it have?
            11. What do they need for a locker?
            12. On which days is the museum closed?
            13. Are they allowed to take photos?
            14. When was the harbor built, and where in the museum is that told?
            """),
        TextKindTask(
            id: "short-chat-code-gen256",
            title: "A Python module for lending books",
            summary: "Up to 256 tokens of a program. For rows with and without a helper model.",
            prompt: """
            Write a Python module for a small library that lends books. Use a class Library with methods to add a book, lend it to a member, take it back, list the books that are overdue on a given date, and save everything to a JSON file and load it again. Give every method type hints and a docstring, raise an error of your own when a book is not there, and finish with a short example of use.
            """),
        TextKindTask(
            id: "short-chat-sums-gen256",
            title: "Ten word problems",
            summary: "Up to 256 tokens of sums. For rows with and without a helper model.",
            prompt: """
            Solve these ten problems one after the other. For each one, write the calculation with its numbers, and then the answer in a full sentence.
            1. A bakery sells 48 loaves in the morning and a third as many in the afternoon. A loaf costs 3.50 euros. How much money does it take in that day?
            2. A train leaves at 9:15 and arrives at 13:40. It stops twice for 8 minutes. For how many minutes does it move?
            3. A tank holds 360 liters and is five eighths full. A pump takes out 9 liters a minute. After how many minutes is it empty?
            4. Three friends share the cost of a trip. The hotel costs 246 euros, the food 87 euros and the fuel 54 euros. One of them has already paid the fuel. How much does this friend still pay?
            5. A garden is 18 meters long and 12.5 meters wide. A path of 1 meter runs around the outside. How large is the area of the path?
            6. A shop lowers the price of a coat from 160 euros by 25 percent and later the new price by 10 percent. What does the coat cost now?
            7. A car uses 6.4 liters of fuel for 100 kilometers. How many liters does it use for 325 kilometers, and what do they cost at 1.70 euros a liter?
            8. A class of 28 pupils has 4 more girls than boys. How many girls are in it?
            9. A film starts at 19:50 and lasts 2 hours and 35 minutes, with a break of 15 minutes. When does it end?
            10. A recipe for 4 people needs 300 grams of flour and 6 eggs. How much flour and how many eggs are needed for 10 people?
            """),
    ]
}
